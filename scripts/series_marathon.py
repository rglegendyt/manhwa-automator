"""Archive active series parts to Google Drive and stitch a FULL MOVIE marathon on series finale (MAX_PARTS_PER_SERIES)."""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload

sys.path.insert(0, str(Path(__file__).resolve().parent))
from image_qa import pick_best_clean_image
from make_thumbnail import pick_hud_theme, render_hud_thumbnail_playwright, _render_hud_pillow_fallback
from youtube_extras import add_video_to_playlist, ensure_playlist, sanitize_playlist_title


def safe_slug(series_title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (series_title or "manhwa").lower()).strip("-")[:48] or "manhwa"


def _escape_drive_q(val: str) -> str:
    return str(val).replace("\\", "\\\\").replace("'", "\\'")


def build_marathon_title(series_title: str, p_first: int, p_last: int, lang: str) -> str:
    clean = sanitize_playlist_title(series_title, lang) or "Manhwa"
    suffix = (
        f" | FULL MOVIE (Parts {p_first}-{p_last}) | Manhwa Hindi"
        if lang == "hi"
        else f" | FULL MOVIE (Parts {p_first}-{p_last}) | Manhwa Recap"
    )
    max_base = max(12, 100 - len(suffix))
    if len(clean) > max_base:
        trimmed = clean[:max_base].rsplit(" ", 1)[0]
        clean = (trimmed if len(trimmed) >= 12 else clean[:max_base]).rstrip(" -|:,")
    return (clean + suffix)[:100]


def fmt_ts(sec: float) -> str:
    total = max(0, int(sec))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"


def load_yt(token_path: Path):
    info = json.loads(token_path.read_text(encoding="utf-8"))
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def load_drive(raw_tok: str):
    info = json.loads(raw_tok)
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
    return build("drive", "v3", credentials=creds)


def ensure_folder(drive, name: str, parent_id: str | None = None) -> str:
    esc = _escape_drive_q(name)
    q = f"mimeType='application/vnd.google-apps.folder' and name='{esc}' and trashed=false"
    if parent_id:
        q += f" and '{parent_id}' in parents"
    files = drive.files().list(q=q, fields="files(id,name)", pageSize=10).execute().get("files", [])
    if files:
        return files[0]["id"]
    meta = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        meta["parents"] = [parent_id]
    return drive.files().create(body=meta, fields="id").execute()["id"]


def probe_duration(mp4: Path) -> float:
    res = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(mp4)],
        capture_output=True, text=True, check=True,
    )
    return float(res.stdout.strip())


def notify_discord(title: str, description: str) -> None:
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not hook:
        return
    payload = json.dumps({
        "embeds": [{
            "title": title,
            "description": description[:4000],
            "color": 0xE67E22,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }]
    }).encode("utf-8")
    req = urllib.request.Request(hook, data=payload, headers={"Content-Type": "application/json", "User-Agent": "YouTubeAutoNotifier/1.0"})
    try:
        urllib.request.urlopen(req, timeout=20).close()
    except Exception as e:
        print(f"[MARATHON] Discord warn: {e}", flush=True)


def archive_part(series_title: str, part: int, hi_mp4: Path, en_mp4: Path) -> None:
    raw_tok = os.environ.get("GDRIVE_TOKEN", "").strip()
    if not raw_tok:
        print("[MARATHON] GDRIVE_TOKEN not set — skipping part archive.", flush=True)
        return
    drive = load_drive(raw_tok)
    root_id = ensure_folder(drive, "YouTube-Backups")
    arch_id = ensure_folder(drive, "series-archive", parent_id=root_id)
    slug = safe_slug(series_title)
    s_id = ensure_folder(drive, slug, parent_id=arch_id)

    for lang, fp in (("hi", hi_mp4), ("en", en_mp4)):
        if not fp.exists() or fp.stat().st_size == 0:
            continue
        rname = f"part_{part:02d}_{lang}.mp4"
        # Replace existing file of same part/lang if re-run
        old = drive.files().list(q=f"name='{_escape_drive_q(rname)}' and '{s_id}' in parents and trashed=false", fields="files(id)").execute().get("files", [])
        for o in old:
            try:
                drive.files().delete(fileId=o["id"]).execute()
            except Exception as de:
                print(f"[MARATHON] Old archive delete warn ({rname}): {de}", flush=True)
        media = MediaFileUpload(str(fp), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
        req = drive.files().create(body={"name": rname, "parents": [s_id]}, media_body=media, fields="id")
        resp = None
        while resp is None:
            _, resp = req.next_chunk()
        print(f"[MARATHON] Archived {rname} ({fp.stat().st_size // 1024} KB) -> series-archive/{slug}", flush=True)


def build_chapters(part_durations: list[tuple[int, float]]) -> str:
    lines = ["Chapters:"]
    cursor = 0.0
    for pnum, dur in part_durations:
        lines.append(f"{fmt_ts(cursor)} Part {pnum}")
        cursor += dur
    return "\n".join(lines)


def _shot_sort_key(path: Path) -> tuple[int, str]:
    m = re.search(r"(\d+)", path.stem)
    return (int(m.group(1)) if m else 999999, path.name)


def _pick_marathon_thumb_src(fallback_src: Path) -> Path:
    cands: list[Path] = []
    if fallback_src.exists():
        cands.append(fallback_src)
        img_dir = fallback_src.parent
        cands.extend(sorted((p for p in img_dir.glob("shot_*.png") if p != fallback_src), key=_shot_sort_key))
    best, _ = pick_best_clean_image(cands)
    return best if best is not None else fallback_src


def stitch_and_upload(series_title: str, hi_thumb_src: Path, en_thumb_src: Path, hi_tok: Path, en_tok: Path, tags: str) -> None:
    raw_tok = os.environ.get("GDRIVE_TOKEN", "").strip()
    if not raw_tok:
        print("[MARATHON] GDRIVE_TOKEN not set — cannot download archived parts.", flush=True)
        return
    drive = load_drive(raw_tok)
    root_id = ensure_folder(drive, "YouTube-Backups")
    arch_id = ensure_folder(drive, "series-archive", parent_id=root_id)
    slug = safe_slug(series_title)
    fld_res = drive.files().list(q=f"name='{_escape_drive_q(slug)}' and '{arch_id}' in parents and mimeType='application/vnd.google-apps.folder' and trashed=false", fields="files(id)").execute().get("files", [])
    if not fld_res:
        print(f"[MARATHON] No archive folder found for {slug} — skipping.", flush=True)
        return
    s_id = fld_res[0]["id"]
    files = drive.files().list(q=f"'{s_id}' in parents and trashed=false", fields="files(id,name)", pageSize=50).execute().get("files", [])

    work = Path("_marathon_work")
    work.mkdir(exist_ok=True)
    uploaded_links = []
    eligible_langs = 0
    succeeded_langs = 0

    for lang, tok_path, thumb_src in (("hi", hi_tok, hi_thumb_src), ("en", en_tok, en_thumb_src)):
        lang_files = sorted(
            [f for f in files if f["name"].endswith(f"_{lang}.mp4") and f["name"].startswith("part_")],
            key=lambda x: x["name"],
        )
        if len(lang_files) < 2:
            print(f"[MARATHON] {lang.upper()}: only {len(lang_files)} archived part(s) — need >= 2 to stitch.", flush=True)
            continue
        eligible_langs += 1

        local_parts = []
        part_durs = []
        for f in lang_files:
            dest = work / f["name"]
            req = drive.files().get_media(fileId=f["id"])
            with open(dest, "wb") as fh:
                dl = MediaIoBaseDownload(fh, req, chunksize=8 * 1024 * 1024)
                done = False
                while not done:
                    _, done = dl.next_chunk()
            m_p = re.search(r"part_(\d+)_", f["name"])
            pnum = int(m_p.group(1)) if m_p else len(local_parts) + 1
            dur = probe_duration(dest)
            local_parts.append(dest)
            part_durs.append((pnum, dur))
            print(f"[MARATHON] Downloaded {f['name']} ({dur / 60:.1f} min)", flush=True)

        concat_txt = work / f"concat_{lang}.txt"
        concat_lines = [f"file '{p.resolve().as_posix().replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for p in local_parts]
        concat_txt.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
        out_mp4 = work / f"full_movie_{slug}_{lang}.mp4"
        res = subprocess.run(
            ["ffmpeg", "-y", "-fflags", "+genpts", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out_mp4)],
            capture_output=True, text=True,
        )
        if res.returncode != 0:
            print(f"[MARATHON] Stream-copy failed for {lang}, re-encoding cleanly...", flush=True)
            subprocess.run(
                ["ffmpeg", "-y", "-fflags", "+genpts", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(out_mp4)],
                check=True,
            )

        p_first, p_last = part_durs[0][0], part_durs[-1][0]
        total_min = sum(d for _, d in part_durs) / 60.0
        chapters = build_chapters(part_durs)
        theme = pick_hud_theme(series_title)
        chosen_thumb = _pick_marathon_thumb_src(thumb_src)
        thumb_out = work / f"marathon_thumb_{lang}.jpg"
        if chosen_thumb.exists():
            if not render_hud_thumbnail_playwright(chosen_thumb, "FULL MOVIE", f"PARTS {p_first}-{p_last}", thumb_out, theme_name=theme, badge_text="HI" if lang == "hi" else "EN"):
                _render_hud_pillow_fallback(chosen_thumb, "FULL MOVIE", f"PARTS {p_first}-{p_last}", thumb_out, theme, "HI" if lang == "hi" else "EN")

        clean_series = sanitize_playlist_title(series_title, lang) or series_title
        umbrella_pl = "Manhwa Recaps | Hindi" if lang == "hi" else "Manhwa Recaps | English"
        series_pl = f"{clean_series} | {'Hindi' if lang == 'hi' else 'English'}"
        title = build_marathon_title(series_title, p_first, p_last, lang)
        desc = (
            f"Poori kahani ek saath ({total_min:.0f} min marathon)! Parts {p_first} se {p_last} tak complete movie.\n\n{chapters}\n\nSubscribe for the next brand-new series!"
            if lang == "hi"
            else f"Watch the complete {total_min:.0f}-minute story marathon (Parts {p_first}-{p_last}) in one video!\n\n{chapters}\n\nSubscribe for the next brand-new series!"
        )
        cmd = [
            sys.executable, "scripts/06_upload_youtube.py",
            "--token", str(tok_path),
            "--video", str(out_mp4),
            "--title", title,
            "--description", desc,
            "--tags", f"{tags},full movie,marathon,complete series",
            "--privacy", "public",
            "--lang", lang,
            "--playlist", umbrella_pl,
        ]
        if thumb_out.exists():
            cmd += ["--thumbnail", str(thumb_out)]
        up = subprocess.run(cmd, capture_output=True, text=True)
        print(up.stdout, flush=True)
        if up.returncode == 0:
            m_u = re.search(r"https://youtu\.be/([A-Za-z0-9_-]+)", up.stdout)
            if m_u:
                vid_id = m_u.group(1)
                uploaded_links.append(f"{lang.upper()} Full Movie ({total_min:.0f}m): https://youtu.be/{vid_id}")
                succeeded_langs += 1
                try:
                    yt = load_yt(tok_path)
                    spid = ensure_playlist(yt, series_pl, description=f"Complete multi-part series: {series_pl}")
                    if spid:
                        add_video_to_playlist(yt, spid, vid_id)
                except Exception as pe:
                    print(f"[MARATHON] Series playlist sync warn ({lang}): {pe}", flush=True)
        else:
            print(f"[MARATHON] Upload failed ({lang}): {up.stderr}", flush=True)
        for p in local_parts + [out_mp4]:
            p.unlink(missing_ok=True)

    if uploaded_links:
        notify_discord(f"🎬 FULL MOVIE Marathon Uploaded — {series_title}", "\n".join(uploaded_links))
    if eligible_langs > 0 and succeeded_langs == eligible_langs:
        try:
            drive.files().delete(fileId=s_id).execute()
            print(f"[MARATHON] Cleaned up Drive archive folder series-archive/{slug}", flush=True)
        except Exception as e:
            print(f"[MARATHON] Drive cleanup warn: {e}", flush=True)
    elif eligible_langs > 0:
        print(f"[MARATHON] Keeping Drive archive folder series-archive/{slug} ({succeeded_langs}/{eligible_langs} languages uploaded).", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_arc = sub.add_parser("archive")
    p_arc.add_argument("--series", required=True)
    p_arc.add_argument("--part", type=int, required=True)
    p_arc.add_argument("--hi-mp4", required=True)
    p_arc.add_argument("--en-mp4", required=True)

    p_st = sub.add_parser("stitch")
    p_st.add_argument("--series", required=True)
    p_st.add_argument("--hi-thumb-src", required=True)
    p_st.add_argument("--en-thumb-src", required=True)
    p_st.add_argument("--token-hi", default="secrets/yt_token_hi.json")
    p_st.add_argument("--token-en", default="secrets/yt_token_en.json")
    p_st.add_argument("--tags", default="manhwa")

    args = parser.parse_args()
    if args.cmd == "archive":
        archive_part(args.series, args.part, Path(args.hi_mp4), Path(args.en_mp4))
    else:
        stitch_and_upload(args.series, Path(args.hi_thumb_src), Path(args.en_thumb_src), Path(args.token_hi), Path(args.token_en), args.tags)


if __name__ == "__main__":
    main()
