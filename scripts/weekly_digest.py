"""Weekly YouTube Analytics Digest + Drive Cleanup (>7 days) + Winning-Trends Feedback Loop.

Runs every Sunday (13:00 UTC / 6:30 PM IST):
  1. Queries YouTube Analytics v2 (last 7 days + last 30 days) for BOTH channels.
  2. Sends a rich colored Discord embed card with views, watch hours, subs gained & Top 3 videos.
  3. Extracts top-performing themes/keywords from the last 30 days -> saves winning_trends.json.
  4. Deletes backup folders inside YouTube-Backups/ on Google Drive older than 7 days.
"""
import json
import os
import re
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

STOP_WORDS = {
    "the", "and", "for", "that", "this", "with", "from", "into", "your", "you",
    "was", "were", "are", "his", "her", "she", "him", "who", "what", "when",
    "why", "how", "all", "but", "not", "out", "day", "next", "part", "episode",
    "manhwa", "hindi", "english", "story", "stories", "recap", "shorts", "short",
    "kahaanix", "storyversex", "explained", "full", "video", "new",
}


def load_creds(raw_token: str) -> Credentials:
    info = json.loads(raw_token)
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
    return creds


def send_discord(title: str, description: str) -> None:
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not hook:
        print("[DIGEST] No DISCORD_WEBHOOK_URL — skipping.", flush=True)
        return
    payload = json.dumps({
        "embeds": [{
            "title": title,
            "description": description[:4000],
            "color": 0x9B59B6,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }]
    }).encode("utf-8")
    req = urllib.request.Request(
        hook,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "YouTubeAutoNotifier/1.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        print(f"[DIGEST] Discord sent (HTTP {r.status})", flush=True)


def extract_keywords(titles: list[str], top_n: int = 8) -> list[str]:
    counts: Counter = Counter()
    for t in titles:
        clean = re.split(r"[|—–#]", t)[0].lower()
        for w in re.findall(r"[a-z]{4,}", clean):
            if w not in STOP_WORDS:
                counts[w] += 1
    return [w for w, _ in counts.most_common(top_n)]


def analyze_channel(label: str, raw_token: str) -> tuple[str, dict]:
    if not raw_token:
        return f"**{label}:** token missing", {}
    creds = load_creds(raw_token)
    yt = build("youtube", "v3", credentials=creds)
    ya = build("youtubeAnalytics", "v2", credentials=creds)

    end_d = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    start_7 = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    start_30 = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")

    # 7-day totals
    r7 = ya.reports().query(
        ids="channel==MINE",
        startDate=start_7,
        endDate=end_d,
        metrics="views,estimatedMinutesWatched,subscribersGained",
    ).execute()
    row7 = (r7.get("rows") or [[0, 0, 0]])[0]
    views7, mins7, subs7 = int(row7[0]), float(row7[1]), int(row7[2])

    # 30-day top videos (to identify what actually works!)
    r30 = ya.reports().query(
        ids="channel==MINE",
        startDate=start_30,
        endDate=end_d,
        metrics="views,estimatedMinutesWatched",
        dimensions="video",
        sort="-estimatedMinutesWatched",
        maxResults=15,
    ).execute()
    vid_rows = r30.get("rows") or []
    vid_ids = [vr[0] for vr in vid_rows]
    titles_map = {}
    if vid_ids:
        vinfo = yt.videos().list(part="snippet", id=",".join(vid_ids[:15])).execute()
        for it in vinfo.get("items", []):
            titles_map[it["id"]] = it["snippet"]["title"]

    ranked = []
    for vr in vid_rows:
        vid, v, m = vr[0], int(vr[1]), float(vr[2])
        title = titles_map.get(vid, vid)
        score = round(v * 0.4 + m * 0.6, 2)
        ranked.append({"video_id": vid, "title": title, "views": v, "watch_min": round(m, 1), "score": score})

    ranked.sort(key=lambda x: x["score"], reverse=True)
    top3 = ranked[:3]
    top_titles = [x["title"] for x in ranked[:6]]
    keywords = extract_keywords(top_titles)

    lines = [
        f"**{label}** *(Last 7 days)*",
        f"• Views: **{views7}** | Watch time: **{mins7 / 60:.1f} hrs** | Subs: **+{subs7}**",
    ]
    if top3:
        lines.append("• **Top Videos (30d):**")
        for i, item in enumerate(top3, 1):
            lines.append(f"  {i}. [{item['title'][:52]}](https://youtu.be/{item['video_id']}) — {item['views']}v, {item['watch_min']}m")
    if keywords:
        lines.append(f"• **Winning Themes:** `{', '.join(keywords[:6])}`")

    return "\n".join(lines), {"top_titles": top_titles, "winning_keywords": keywords}


def cleanup_old_drive_backups(max_age_days: int = 7) -> str:
    raw_tok = os.environ.get("GDRIVE_TOKEN", "").strip()
    if not raw_tok:
        return "Drive cleanup: skipped (no token)"
    try:
        drive = build("drive", "v3", credentials=load_creds(raw_tok))
        root_res = drive.files().list(
            q="name='YouTube-Backups' and mimeType='application/vnd.google-apps.folder' and trashed=false",
            fields="files(id)",
            pageSize=5,
        ).execute()
        roots = root_res.get("files", [])
        if not roots:
            return "Drive cleanup: no YouTube-Backups folder yet"
        root_id = roots[0]["id"]
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        folders = drive.files().list(
            q=f"'{root_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false",
            fields="files(id,name,createdTime)",
            pageSize=100,
        ).execute().get("files", [])
        deleted = 0
        for fld in folders:
            if fld.get("name") == "series-archive":
                continue
            ct = datetime.fromisoformat(fld["createdTime"].replace("Z", "+00:00"))
            if ct < cutoff:
                drive.files().delete(fileId=fld["id"]).execute()
                deleted += 1
                print(f"[DRIVE-CLEAN] Deleted old backup folder: {fld['name']}", flush=True)
        return f"Drive cleanup: deleted **{deleted}** backup folder(s) older than {max_age_days} days"
    except Exception as e:
        print(f"[DRIVE-CLEAN] Error: {e}", flush=True)
        return f"Drive cleanup error: {e}"


def main() -> None:
    sections = []
    hi_txt, hi_trends = analyze_channel("Hindi (KahaaniXHindi)", os.environ.get("YT_TOKEN_HI", "").strip())
    en_txt, en_trends = analyze_channel("English (StoryVerseX Stories)", os.environ.get("YT_TOKEN_EN", "").strip())
    sections.extend([hi_txt, "", en_txt])

    all_kw = []
    for kw in [*(hi_trends.get("winning_keywords") or []), *(en_trends.get("winning_keywords") or [])]:
        if kw not in all_kw:
            all_kw.append(kw)
    top_titles = [*(hi_trends.get("top_titles") or [])[:3], *(en_trends.get("top_titles") or [])[:3]]

    hi_kw = (hi_trends.get("winning_keywords") or [])[:8]
    en_kw = (en_trends.get("winning_keywords") or [])[:8]
    hi_top = (hi_trends.get("top_titles") or [])[:3]
    en_top = (en_trends.get("top_titles") or [])[:3]
    trends_doc = {
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "winning_keywords_hi": hi_kw,
        "winning_keywords_en": en_kw,
        "winning_keywords": all_kw[:10],
        "top_titles_hi": hi_top,
        "top_titles_en": en_top,
        "top_titles": top_titles,
    }
    Path("winning_trends.json").write_text(json.dumps(trends_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[DIGEST] Saved winning_trends.json: {all_kw[:8]}", flush=True)

    clean_note = cleanup_old_drive_backups(7)
    sections.extend(["", f"🧹 {clean_note}"])

    report = "\n".join(sections)
    print(report, flush=True)
    send_discord("📊 Weekly YouTube Analytics Digest", report)


if __name__ == "__main__":
    main()
