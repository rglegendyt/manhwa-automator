"""Auto-link multi-part manhwa episodes on YouTube (Part N <-> Part N-1) and persist part_videos in series_state.json."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build


def load_yt(token_path: Path):
    info = json.loads(token_path.read_text(encoding="utf-8"))
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def prepend_line_to_description(desc: str, line: str, marker: str) -> str:
    if marker.lower() in desc.lower():
        return desc
    new_desc = f"{line}\n\n{desc.lstrip()}"
    return new_desc[:4950]


def append_next_part_line(desc: str, line: str, next_url: str) -> str:
    if next_url in desc:
        return desc
    # Insert right after any existing Previous Part header or at top for visibility
    parts = desc.split("\n\n", 1)
    if parts and ("previous part" in parts[0].lower() or "pichla part" in parts[0].lower()):
        head = f"{parts[0]}\n{line}"
        return (f"{head}\n\n{parts[1]}" if len(parts) > 1 else head)[:4950]
    return f"{line}\n\n{desc.lstrip()}"[:4950]


def update_video_description(yt, video_id: str, new_desc_fn) -> bool:
    resp = yt.videos().list(part="snippet", id=video_id).execute()
    items = resp.get("items", [])
    if not items:
        print(f"[LINK] Video {video_id} not found — skipping description update.", flush=True)
        return False
    snip = items[0]["snippet"]
    old_desc = snip.get("description", "")
    new_desc = new_desc_fn(old_desc)
    if new_desc == old_desc:
        print(f"[LINK] {video_id} already linked — skipping.", flush=True)
        return True
    snip["description"] = new_desc
    yt.videos().update(part="snippet", body={"id": video_id, "snippet": snip}).execute()
    print(f"[LINK] Updated description for https://youtu.be/{video_id}", flush=True)
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", default="series_state.json")
    parser.add_argument("--lang", required=True, choices=["hi", "en"])
    parser.add_argument("--token", required=True)
    parser.add_argument("--video-id", required=True)
    parser.add_argument("--part", type=int, required=True)
    parser.add_argument("--title", default="")
    parser.add_argument("--series-title", default="")
    args = parser.parse_args()

    state_path = Path(args.state)
    if not state_path.exists():
        print("[LINK] No series_state.json — skipping.", flush=True)
        return

    state = json.loads(state_path.read_text(encoding="utf-8"))
    pv = state.setdefault("part_videos", {})
    lang_list = pv.setdefault(args.lang, [])

    # Reset tracking if this is a brand-new Part 1
    if args.part == 1:
        lang_list = []
        pv[args.lang] = lang_list

    new_url = f"https://youtu.be/{args.video_id}"
    prev_entry = next((x for x in reversed(lang_list) if int(x.get("part", 0)) == args.part - 1 and x.get("video_id") != args.video_id), None)

    yt = None
    if prev_entry and Path(args.token).exists():
        prev_id = prev_entry["video_id"]
        prev_url = f"https://youtu.be/{prev_id}"
        try:
            yt = load_yt(Path(args.token))
            prev_lbl = f"◀️ Pichla Part (Part {args.part - 1}): {prev_url}" if args.lang == "hi" else f"◀️ Previous Part (Part {args.part - 1}): {prev_url}"
            next_lbl = f"▶️ Agla Part (Part {args.part}): {new_url}" if args.lang == "hi" else f"▶️ Next Part (Part {args.part}): {new_url}"
            update_video_description(yt, args.video_id, lambda d: prepend_line_to_description(d, prev_lbl, prev_url))
            update_video_description(yt, prev_id, lambda d: append_next_part_line(d, next_lbl, new_url))
        except Exception as e:
            print(f"[LINK] Warning while linking Part {args.part - 1} <-> Part {args.part}: {e}", flush=True)

    # Record current part (idempotent)
    lang_list[:] = [x for x in lang_list if int(x.get("part", 0)) != args.part]
    lang_list.append({
        "part": args.part,
        "video_id": args.video_id,
        "url": new_url,
        "title": args.title[:100],
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
    })
    lang_list.sort(key=lambda x: int(x.get("part", 0)))

    # Only create a dedicated per-series playlist once a series proves itself at Part 2+
    # (prevents 1-video orphan playlists when Part 1 pauses under MIN_VIEWS_TO_CONTINUE).
    raw_series = (args.series_title or state.get("series_title") or "").strip()
    if args.part >= 2 and raw_series and Path(args.token).exists():
        try:
            from youtube_extras import add_video_to_playlist, ensure_playlist, sanitize_playlist_title

            if yt is None:
                yt = load_yt(Path(args.token))
            clean_series = sanitize_playlist_title(raw_series, args.lang)
            suffix = "Hindi" if args.lang == "hi" else "English"
            pl_name = f"{clean_series} | {suffix}"
            pid = ensure_playlist(yt, pl_name, description=f"Complete multi-part series: {pl_name}")
            if pid:
                for pos, entry in enumerate(lang_list):
                    vid = str(entry.get("video_id") or "").strip()
                    if vid:
                        add_video_to_playlist(yt, pid, vid, position=pos)
                print(f"[LINK] Synced {len(lang_list)} part(s) into series playlist '{pl_name}' ({pid}).", flush=True)
        except Exception as e:
            print(f"[LINK] Warning while syncing series playlist: {e}", flush=True)
    elif args.part == 1:
        print("[LINK] Part 1 uploaded to umbrella playlist only (series playlist deferred until Part 2).", flush=True)

    state_path.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"[LINK] Saved {args.lang.upper()} Part {args.part} ({args.video_id}) to series_state.json ({len(lang_list)} part(s) tracked).", flush=True)


if __name__ == "__main__":
    main()
