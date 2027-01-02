"""Upload failed run MP4s/thumbnails/metadata to Google Drive (YouTube-Backups/<label>)."""
import argparse
import json
import os
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

MIME_MAP = {
    ".mp4": "video/mp4",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".json": "application/json",
    ".txt": "text/plain",
}


def load_drive(raw_token: str):
    info = json.loads(raw_token)
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
    return build("drive", "v3", credentials=creds)


def ensure_folder(drive, name: str, parent_id: str | None = None) -> str:
    q = f"mimeType='application/vnd.google-apps.folder' and name='{name}' and trashed=false"
    if parent_id:
        q += f" and '{parent_id}' in parents"
    resp = drive.files().list(q=q, fields="files(id,name)", pageSize=10).execute()
    files = resp.get("files", [])
    if files:
        return files[0]["id"]
    meta = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
    if parent_id:
        meta["parents"] = [parent_id]
    created = drive.files().create(body=meta, fields="id").execute()
    return created["id"]


def collect_files() -> list[Path]:
    found = []
    for pattern in (
        "episodes/*/output/*.mp4",
        "episodes/*/output/thumb*.jpg",
        "episodes/*/output/youtube_*.txt",
        "episodes/*/episode.json",
        "episodes/*/ab_variants.json",
        "episodes/*/audio/captions.srt",
    ):
        for p in sorted(Path(".").glob(pattern)):
            if p.is_file() and p.stat().st_size > 0:
                found.append(p)
    return found


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", required=True, help="Subfolder name inside YouTube-Backups")
    args = parser.parse_args()

    raw_tok = os.environ.get("GDRIVE_TOKEN", "").strip()
    if not raw_tok:
        print("[DRIVE] GDRIVE_TOKEN not set — skipping backup.", flush=True)
        return

    files = collect_files()
    if not files:
        print("[DRIVE] No output files found to back up.", flush=True)
        return

    drive = load_drive(raw_tok)
    root_id = ensure_folder(drive, "YouTube-Backups")
    run_id = ensure_folder(drive, args.label, parent_id=root_id)

    for fp in files:
        mime = MIME_MAP.get(fp.suffix.lower(), "application/octet-stream")
        # Include episode folder name to avoid collisions (e.g. ep02/episode.json)
        remote_name = f"{fp.parent.parent.name if fp.parent.name in ('output', 'audio') else fp.parent.name}_{fp.name}"
        media = MediaFileUpload(str(fp), mimetype=mime, chunksize=8 * 1024 * 1024, resumable=True)
        req = drive.files().create(
            body={"name": remote_name, "parents": [run_id]},
            media_body=media,
            fields="id,name",
        )
        resp = None
        while resp is None:
            _, resp = req.next_chunk()
        print(f"[DRIVE] Uploaded {remote_name} ({fp.stat().st_size // 1024} KB)", flush=True)
    print(f"[DRIVE] Backup complete -> YouTube-Backups/{args.label} ({len(files)} files)", flush=True)


if __name__ == "__main__":
    main()
