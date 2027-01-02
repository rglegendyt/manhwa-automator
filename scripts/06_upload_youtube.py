"""Upload a rendered episode MP4 + custom thumbnail to YouTube with auto chapters & playlist assignment."""
import argparse
import json
from datetime import datetime, timedelta, timezone
import re
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from youtube_extras import add_video_to_playlist, build_chapters_text, ensure_playlist



FALLBACK_TAGS = {
    "hi": [
        "manhwa hindi", "manhwa explained in hindi", "manhwa recap hindi",
        "system manhwa", "webtoon hindi", "anime hindi", "ai manhwa",
        "op mc manhwa", "revenge manhwa", "action manhwa", "fantasy manhwa",
        "manhwa story hindi", "hindi storytelling", "new manhwa 2027",
        "manga explained in hindi", "manhwa explanation", "hindi anime recap",
        "manhwa hindi dubbed", "solo leveling type manhwa", "billionaire manhwa",
        "hunter manhwa", "dungeon manhwa", "awakening manhwa", "rebirth manhwa",
        "level up manhwa", "thriller manhwa", "manhwa summary hindi",
        "hindi story", "webtoon", "manhwa", "anime", "manga", "recap", "op mc",
        "story", "hindi", "comic", "action", "fantasy", "system", "revenge", "drama",
    ],
    "en": [
        "manhwa recap", "manhwa explained", "system manhwa", "webtoon recap",
        "op mc manhwa", "revenge manhwa", "action manhwa", "fantasy manhwa",
        "ai manhwa", "best manhwa", "manhwa summary", "overpowered mc",
        "manhwa story", "new manhwa 2027", "manhwa recommendation",
        "solo leveling type manhwa", "billionaire manhwa", "hunter manhwa",
        "dungeon manhwa", "awakening manhwa", "rebirth manhwa", "level up manhwa",
        "action webtoon", "fantasy webtoon", "anime recap", "manga recap",
        "manhwa reading", "top manhwa", "manhwa", "webtoon", "anime", "manga",
        "recap", "op mc", "story", "comic", "action", "fantasy", "system", "revenge",
    ],
}


def _yt_tag_len(tags_list: list[str]) -> int:
    if not tags_list:
        return 0
    return sum(len(t) + (2 if " " in t else 0) for t in tags_list) + (len(tags_list) - 1)


def pack_tags(tags: list[str], lang: str, max_chars: int = 490, min_chars: int = 459) -> list[str]:
    lang_key = "en" if str(lang).lower().startswith("en") else "hi"
    out, seen = [], set()
    for raw in [*(tags or []), *FALLBACK_TAGS[lang_key]]:
        t = re.sub(r"[<>]", "", str(raw)).strip()
        low = t.lower()
        if not t or low in seen or len(t) > 30:
            continue
        if _yt_tag_len(out + [t]) > max_chars:
            continue
        out.append(t)
        seen.add(low)
        if _yt_tag_len(out) >= 480:
            break
    if _yt_tag_len(out) < min_chars:
        for raw in sorted(FALLBACK_TAGS[lang_key], key=len):
            t = re.sub(r"[<>]", "", str(raw)).strip()
            low = t.lower()
            if not t or low in seen or len(t) > 30:
                continue
            if _yt_tag_len(out + [t]) <= max_chars:
                out.append(t)
                seen.add(low)
            if _yt_tag_len(out) >= min_chars:
                break
    return out

def load_service(token_path: Path):
    info = json.loads(token_path.read_text(encoding="utf-8"))
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def upload_video(
    token_path: Path,
    video_path: Path,
    thumb_path: Path | None,
    title: str,
    description: str,
    tags: list[str],
    privacy: str = "public",
    default_lang: str = "hi",
    episode_json: Path | None = None,
    playlist_title: str = "",
    captions_path: Path | None = None,
    publish_at_utc: str = "",
) -> str:
    yt = load_service(token_path)
    tags = pack_tags(tags, default_lang, 490, 459)
    full_desc = description.strip()
    if episode_json and episode_json.exists():
        chapters = build_chapters_text(episode_json)
        if chapters and "00:00" not in full_desc:
            full_desc = f"{full_desc}\n\n{chapters}"
    if tags:
        existing_ht = {h.lower() for h in re.findall(r"#[a-zA-Z0-9_]+", full_desc)}
        ht_list = []
        for t in tags:
            slug = re.sub(r"[^a-zA-Z0-9]+", "", t).lower()
            ht = f"#{slug}"
            if slug and ht not in existing_ht and ht not in ht_list:
                ht_list.append(ht)
            if len(existing_ht) + len(ht_list) >= 12:
                break
        if any(x.lower() == "shorts" for x in tags) and "#shorts" not in existing_ht and "#shorts" not in ht_list:
            ht_list = ht_list[:max(0, 11 - len(existing_ht))] + ["#shorts"]
        if ht_list:
            full_desc = f"{full_desc}\n\n{' '.join(ht_list)}"
    status_dict = {"privacyStatus": privacy, "selfDeclaredMadeForKids": False}
    if publish_at_utc and ":" in publish_at_utc:
        hh, mm = [int(x) for x in publish_at_utc.split(":", 1)]
        now = datetime.now(timezone.utc)
        target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        if target <= now + timedelta(minutes=20):
            print(f"[YT] Requested publishAt {target.strftime('%Y-%m-%dT%H:%M:%SZ')} already passed/near — publishing immediately to avoid colliding with tomorrow's slot.", flush=True)
        else:
            status_dict["privacyStatus"] = "private"
            status_dict["publishAt"] = target.strftime("%Y-%m-%dT%H:%M:%SZ")
            print(f"[YT] Scheduled publishAt: {status_dict['publishAt']}", flush=True)
    body = {
        "snippet": {
            "title": title[:100],
            "description": full_desc[:5000],
            "tags": tags,
            "categoryId": "24",
            "defaultLanguage": default_lang,
            "defaultAudioLanguage": default_lang,
        },
        "status": status_dict,
    }
    media = MediaFileUpload(str(video_path), chunksize=8 * 1024 * 1024, resumable=True, mimetype="video/mp4")
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            print(f"  Progress: {int(status.progress() * 100)}%", flush=True)
    video_id = resp["id"]
    print(f"[YT] Uploaded! https://youtu.be/{video_id}")
    if thumb_path and thumb_path.exists():
        upload_thumb = thumb_path
        if thumb_path.stat().st_size > 1_900_000:
            from PIL import Image
            jpg_path = thumb_path.with_suffix(".jpg")
            Image.open(thumb_path).convert("RGB").save(jpg_path, "JPEG", quality=92, optimize=True)
            upload_thumb = jpg_path
        yt.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(upload_thumb))).execute()
        print(f"[YT] Thumbnail set from {upload_thumb.name}")
    if playlist_title:
        try:
            pid = ensure_playlist(yt, playlist_title, description=f"Auto-curated playlist: {playlist_title}")
            if pid:
                add_video_to_playlist(yt, pid, video_id)
                print(f"[YT] Added to playlist: {playlist_title}")
        except Exception as e:
            print(f"[YT] (Playlist skipped: {e})")
    if captions_path and captions_path.exists():
        try:
            cap_name = "Hinglish" if str(default_lang).startswith("hi") else "English"
            yt.captions().insert(
                part="snippet",
                body={
                    "snippet": {
                        "videoId": video_id,
                        "language": default_lang,
                        "name": cap_name,
                        "isDraft": False,
                    }
                },
                media_body=MediaFileUpload(str(captions_path), mimetype="application/octet-stream", resumable=False),
            ).execute()
            print(f"[YT] Captions uploaded from {captions_path.name} ({cap_name})")
        except Exception as e:
            print(f"[YT] (Captions skipped: {e})")
    return video_id


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", required=True)
    parser.add_argument("--video", required=True)
    parser.add_argument("--thumbnail", default="")
    parser.add_argument("--title", required=True)
    parser.add_argument("--description", required=True)
    parser.add_argument("--tags", default="")
    parser.add_argument("--privacy", default="public", choices=["public", "unlisted", "private"])
    parser.add_argument("--lang", default="hi")
    parser.add_argument("--episode-json", default="")
    parser.add_argument("--playlist", default="")
    parser.add_argument("--captions", default="")
    parser.add_argument("--publish-at-utc", default="")
    args = parser.parse_args()
    tags = [t.strip() for t in args.tags.split(",") if t.strip()]
    upload_video(
        Path(args.token),
        Path(args.video),
        Path(args.thumbnail) if args.thumbnail else None,
        args.title,
        args.description,
        tags,
        args.privacy,
        args.lang,
        Path(args.episode_json) if args.episode_json else None,
        args.playlist,
        Path(args.captions) if args.captions else None,
        args.publish_at_utc,
    )


if __name__ == "__main__":
    main()
