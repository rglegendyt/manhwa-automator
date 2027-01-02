"""Shared YouTube metadata helpers: auto chapters, automatic A/B hook scoring, and playlist helpers."""
import json
import re
from pathlib import Path

POWER_WORDS = {
    "system", "awakened", "billionaire", "secret", "revenge", "betrayed", "shocked",
    "impossible", "trap", "hidden", "infinite", "shadow", "king", "boss", "empire",
    "crore", "million", "fired", "twist", "dead", "zero", "level", "max", "power",
    "owner", "ceo", "destroy", "destroyed", "karma", "exposed", "vault", "apocalypse",
}


def fmt_timestamp(sec: float) -> str:
    total = max(0, int(sec))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def build_chapters_text(episode_json_path: Path, max_chapters: int = 10) -> str:
    if not episode_json_path.exists():
        return ""
    data = json.loads(episode_json_path.read_text(encoding="utf-8"))
    scenes = data.get("scenes", [])
    if not scenes:
        return ""

    offset = float(data.get("cold_open_sec", 0.0))
    explicit: list[tuple[float, str]] = []
    ui_fallback: list[tuple[float, str]] = []
    cursor = offset
    last_exp = -999.0
    last_ui = -999.0
    for idx, sc in enumerate(scenes):
        dur = float(sc.get("duration", 0.0))
        label = (sc.get("chapter") or "").strip()
        if idx == 0:
            explicit.append((0.0, "Cold Open" if offset > 0 else (label or "Intro")))
            last_exp = 0.0
        elif label and (cursor - last_exp >= 15.0):
            explicit.append((cursor, label))
            last_exp = cursor
        elif sc.get("system_ui") and (cursor - last_ui >= 25.0):
            ui_line = str(sc["system_ui"]).splitlines()[0].strip()[:36]
            ui_fallback.append((cursor, ui_line.title() if ui_line.isupper() else ui_line))
            last_ui = cursor
        cursor += dur

    # Prioritize real act/chapter labels so 40-min episodes don't fill every chapter slot with system alerts
    chapters = explicit if len(explicit) >= 3 else sorted(explicit + ui_fallback, key=lambda x: x[0])

    # Ensure at least 3 meaningful chapters even if Gemini skipped chapter labels
    if len(chapters) < 3 and cursor >= 60.0:
        chapters = [
            (0.0, "Intro"),
            (cursor * 0.35, "The Twist"),
            (cursor * 0.72, "Climax & Resolution"),
        ]
    chapters = chapters[:max_chapters]
    lines = ["Chapters:"] + [f"{fmt_timestamp(ts)} {lbl}" for ts, lbl in chapters]
    return "\n".join(lines)


def score_title(title: str) -> float:
    t = title.strip()
    if not t:
        return -999.0
    low = t.lower()
    words = re.findall(r"[a-zA-Z0-9]+", low)
    score = 0.0
    # Ideal YouTube CTR length: 48-78 chars
    n = len(t)
    if 45 <= n <= 82:
        score += 3.0
    elif n <= 98:
        score += 1.5
    else:
        score -= 2.0
    # Numbers / stakes boost CTR
    if re.search(r"\d", t):
        score += 2.0
    # Curiosity / emotion punctuation
    if any(ch in t for ch in ("!", "?")):
        score += 1.0
    # Power word density (capped)
    hits = sum(1 for w in set(words) if w in POWER_WORDS)
    score += min(4.0, hits * 1.1)
    # Mild penalty for excessive ALL CAPS
    alpha = [c for c in t if c.isalpha()]
    if alpha and sum(1 for c in alpha if c.isupper()) / len(alpha) > 0.65:
        score -= 1.0
    return round(score, 2)


def pick_best_variant(candidates: list[str], fallback: str) -> tuple[str, list[dict]]:
    cleaned = []
    seen = set()
    for c in [*(candidates or []), fallback]:
        s = str(c or "").strip()
        if s and s.lower() not in seen:
            seen.add(s.lower())
            cleaned.append(s)
    if not cleaned:
        return fallback, []
    ranked = sorted(
        [{"text": t, "score": score_title(t)} for t in cleaned],
        key=lambda x: x["score"],
        reverse=True,
    )
    return ranked[0]["text"], ranked


def _norm_playlist_title(title: str) -> str:
    s = (title or "").replace("—", "-").replace("–", "-")
    s = re.sub(r"\s+", " ", s).strip().lower()
    return s


def sanitize_playlist_title(series_title: str, lang: str) -> str:
    s = (series_title or "").strip()
    if lang == "en":
        # Avoid Indian rupee symbol inside English channel playlist titles
        s = re.sub(r"₹\s*(\d[\d,]*)\s*(?:cr(?:ore)?s?)\b", r"$\1M", s, flags=re.I)
        s = s.replace("₹", "Rs ").strip()
    return re.sub(r"\s+", " ", s).strip()


def ensure_playlist(yt, title: str, description: str = "") -> str | None:
    """Find an existing playlist (paginated, dash/whitespace-normalized) or create it; returns playlist ID."""
    if not title:
        return None
    target_norm = _norm_playlist_title(title)
    page_token = None
    while True:
        resp = yt.playlists().list(
            part="snippet", mine=True, maxResults=50, pageToken=page_token
        ).execute()
        for item in resp.get("items", []):
            existing_title = item.get("snippet", {}).get("title", "")
            if _norm_playlist_title(existing_title) == target_norm:
                return item["id"]
        page_token = resp.get("nextPageToken")
        if not page_token:
            break
    created = yt.playlists().insert(
        part="snippet,status",
        body={
            "snippet": {"title": title[:150], "description": description[:5000]},
            "status": {"privacyStatus": "public"},
        },
    ).execute()
    return created.get("id")


def add_video_to_playlist(yt, playlist_id: str, video_id: str, position: int | None = None) -> None:
    try:
        existing = yt.playlistItems().list(
            part="contentDetails",
            playlistId=playlist_id,
            videoId=video_id,
            maxResults=1,
        ).execute()
    except Exception:
        existing = {}
    if existing.get("items"):
        print(f"[YT] Already in playlist ({playlist_id}), skipping duplicate insert.", flush=True)
        return
    sn = {
        "playlistId": playlist_id,
        "resourceId": {"kind": "youtube#video", "videoId": video_id},
    }
    if position is not None:
        sn["position"] = int(position)
    try:
        yt.playlistItems().insert(part="snippet", body={"snippet": sn}).execute()
    except Exception as e:
        if "409" in str(e) or "already exists" in str(e).lower():
            print(f"[YT] Already in playlist ({playlist_id}) [409], ok.", flush=True)
            return
        raise
