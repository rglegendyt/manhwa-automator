"""Smart daily auto-rescue script for manhwa-automator & kahaanix-auto.

Logic:
  1. Checks GitHub Actions API for today's (UTC) runs of the main workflow.
     - If any run succeeded today or is currently queued/in_progress -> exits silently (no duplicate).
  2. Looks for today's latest failed run folder in Google Drive (YouTube-Backups/<prefix>-run-<N>).
     - Tier 1: If finished main MP4s exist in Drive -> downloads them + thumbs + metadata and uploads straight to YouTube.
     - Tier 2: Otherwise dispatches 1 fresh retry of the main workflow (never more than 1 rescue retry per day).
  3. Sends a rich Discord embed only when a rescue upload, retry, or error occurs.
"""
import argparse
import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload


def gh_api(url: str, token: str, method: str = "GET", body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        txt = r.read().decode("utf-8")
        return json.loads(txt) if txt else None


def load_drive(raw_tok: str):
    info = json.loads(raw_tok)
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
    return build("drive", "v3", credentials=creds)


def notify_discord(title: str, status: str, message: str) -> None:
    hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    if not hook:
        print("[RESCUE] No DISCORD_WEBHOOK_URL set — skipping notify.", flush=True)
        return
    color = 0x2ECC71 if status == "success" else (0x3498DB if status == "started" else 0xE74C3C)
    icon = "✅" if status == "success" else ("🚀" if status == "started" else "❌")
    payload = json.dumps({
        "embeds": [{
            "title": f"{icon} {title}",
            "description": message[:4000],
            "color": color,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }]
    }).encode("utf-8")
    req = urllib.request.Request(
        hook,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "YouTubeAutoNotifier/1.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            print(f"[RESCUE] Discord notified (HTTP {r.status})", flush=True)
    except Exception as e:
        print(f"[RESCUE] Discord notify warn: {e}", flush=True)


def find_drive_folder(drive, folder_name: str, parent_id: str | None = None) -> str | None:
    q = f"name='{folder_name}' and mimeType='application/vnd.google-apps.folder' and trashed=false"
    if parent_id:
        q += f" and '{parent_id}' in parents"
    items = drive.files().list(q=q, fields="files(id,name)", pageSize=5).execute().get("files", [])
    return items[0]["id"] if items else None


def download_drive_file(drive, file_id: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = drive.files().get_media(fileId=file_id)
    with open(dest, "wb") as fh:
        dl = MediaIoBaseDownload(fh, req, chunksize=8 * 1024 * 1024)
        done = False
        while not done:
            _, done = dl.next_chunk()


def try_upload_manhwa_from_drive(drive, files: list[dict], dl_dir: Path) -> list[str]:
    """Downloads HI/EN finished MP4s & thumbs and uploads via scripts/06_upload_youtube.py."""
    hi_mp4 = en_mp4 = hi_short = en_short = hi_thumb = en_thumb = hi_json = en_json = hi_srt = en_srt = None
    for f in files:
        name = f["name"]
        dest = dl_dir / name
        if name.endswith(".mp4") or name.endswith(".jpg") or name.endswith("episode.json") or name.endswith(".srt"):
            download_drive_file(drive, f["id"], dest)
            print(f"[RESCUE] Downloaded {name} ({dest.stat().st_size // 1024} KB)", flush=True)
            if "_en_final_" in name and name.endswith(".mp4"):
                en_mp4 = dest
            elif "_final_" in name and name.endswith(".mp4"):
                hi_mp4 = dest
            elif "_en_short_" in name and name.endswith(".mp4"):
                en_short = dest
            elif "_short_" in name and name.endswith(".mp4"):
                hi_short = dest
            elif "thumb_en" in name and name.endswith(".jpg"):
                en_thumb = dest
            elif "thumb_hi" in name and name.endswith(".jpg"):
                hi_thumb = dest
            elif "_en_episode.json" in name:
                en_json = dest
            elif "episode.json" in name:
                hi_json = dest
            elif "_en_" in name and name.endswith(".srt"):
                en_srt = dest
            elif name.endswith(".srt"):
                hi_srt = dest

    if not hi_mp4 and not en_mp4:
        return []

    links = []
    hi_meta = json.loads(hi_json.read_text(encoding="utf-8")) if hi_json and hi_json.exists() else {}
    en_meta = json.loads(en_json.read_text(encoding="utf-8")) if en_json and en_json.exists() else {}
    series = (hi_meta.get("series_title") or "Manhwa Recaps").strip()
    tags = ",".join(hi_meta.get("tags") or ["manhwa"])

    def _run_up(tok_path, mp4, thumb, title, desc, lang, pl, ep_json=None, extra_tags="", captions=None):
        cmd = [
            sys.executable, "scripts/06_upload_youtube.py",
            "--token", tok_path,
            "--video", str(mp4),
            "--title", title,
            "--description", desc,
            "--tags", f"{tags},{extra_tags}" if extra_tags else tags,
            "--privacy", "public",
            "--lang", lang,
            "--playlist", pl,
        ]
        if thumb and thumb.exists():
            cmd += ["--thumbnail", str(thumb)]
        if ep_json and ep_json.exists():
            cmd += ["--episode-json", str(ep_json)]
        if captions and captions.exists():
            cmd += ["--captions", str(captions)]
        res = subprocess.run(cmd, capture_output=True, text=True)
        print(res.stdout, flush=True)
        if res.returncode != 0:
            print(res.stderr, flush=True)
            raise RuntimeError(f"Upload failed for {mp4.name}")
        for line in res.stdout.splitlines():
            if "https://youtu.be/" in line:
                return line.split("https://youtu.be/")[-1].strip().split()[0]
        return ""

    if hi_mp4:
        t = hi_meta.get("episode_title_hi") or hi_meta.get("episode_title") or "Manhwa Hindi"
        d = hi_meta.get("description_hi") or "Subscribe for the next episode!"
        vid = _run_up("secrets/yt_token_hi.json", hi_mp4, hi_thumb, t, d, "hi", f"{series} | Hindi", hi_json, "", hi_srt)
        hi_url = f"https://youtu.be/{vid}" if vid else ""
        links.append(f"HI Main: {hi_url}")
        if hi_short:
            sv = _run_up("secrets/yt_token_hi.json", hi_short, None, f"{t[:85]} #shorts", f"Full episode dekhein: {hi_url}\n\n{d} #shorts #manhwa", "hi", "", None, "shorts")
            links.append(f"HI Short: https://youtu.be/{sv}")
    if en_mp4:
        t = en_meta.get("episode_title_en") or en_meta.get("episode_title") or "Manhwa"
        d = en_meta.get("description_en") or "Subscribe for the next episode!"
        vid = _run_up("secrets/yt_token_en.json", en_mp4, en_thumb, t, d, "en", f"{series} | English", en_json, "", en_srt)
        en_url = f"https://youtu.be/{vid}" if vid else ""
        links.append(f"EN Main: {en_url}")
        if en_short:
            sv = _run_up("secrets/yt_token_en.json", en_short, None, f"{t[:85]} #shorts", f"Watch the full episode: {en_url}\n\n{d} #shorts #manhwa", "en", "", None, "shorts")
            links.append(f"EN Short: https://youtu.be/{sv}")
    return links


def try_upload_kahaanix_from_drive(drive, files: list[dict], dl_dir: Path) -> list[str]:
    """Downloads KahaaniX finished MP4s, thumbs & youtube_*.txt and uploads via run_episode helpers."""
    by_name = {}
    for f in files:
        name = f["name"]
        if any(name.endswith(ext) for ext in (".mp4", ".jpg", ".txt")):
            dest = dl_dir / name
            download_drive_file(drive, f["id"], dest)
            print(f"[RESCUE] Downloaded {name} ({dest.stat().st_size // 1024} KB)", flush=True)
            by_name[name] = dest

    mp4s = [p for n, p in by_name.items() if n.endswith(".mp4")]
    if not mp4s:
        return []

    # Reuse run_episode.py's exact upload/meta/playlist helpers
    import run_episode as kx
    from googleapiclient.discovery import build as gbuild
    links = []
    for lang, tok_env in (("hi", "YT_TOKEN_HI"), ("en", "YT_TOKEN_EN")):
        raw_tok = os.environ.get(tok_env, "").strip()
        if not raw_tok:
            continue
        info = json.loads(raw_tok)
        creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
        if not creds.valid and creds.refresh_token:
            creds.refresh(Request())
        yt = gbuild("youtube", "v3", credentials=creds)

        main_mp4 = next((p for n, p in by_name.items() if n.endswith(f"_{lang}.mp4") and not n.endswith(f"_{lang}_short.mp4")), None)
        short_mp4 = next((p for n, p in by_name.items() if n.endswith(f"_{lang}_short.mp4")), None)
        main_meta = next((p for n, p in by_name.items() if n.endswith(f"youtube_meta_{lang}.txt")), None)
        short_meta = next((p for n, p in by_name.items() if n.endswith(f"youtube_shorts_meta_{lang}.txt")), None)
        main_thumb = next((p for n, p in by_name.items() if n.endswith(f"thumbnail_{lang}.jpg") and not n.endswith(f"thumbnail_{lang}_short.jpg")), None)
        short_thumb = next((p for n, p in by_name.items() if n.endswith(f"thumbnail_{lang}_short.jpg")), None)

        main_vid = None
        if main_mp4 and main_meta:
            meta = kx._parse_meta(main_meta, False)
            vid = kx._upload_video(yt, main_mp4, main_thumb or Path("nonexistent"), meta, lang, is_short=False)
            main_vid = vid
            links.append(f"{lang.upper()} Main: https://youtu.be/{vid}")
        if short_mp4 and short_meta:
            meta = kx._parse_meta(short_meta, True)
            if main_vid:
                u = f"https://youtu.be/{main_vid}"
                meta["description"] = (f"Poori kahani dekhein: {u}\n\n" if lang == "hi" else f"Watch the full story: {u}\n\n") + meta["description"]
            vid = kx._upload_video(yt, short_mp4, short_thumb or Path("nonexistent"), meta, lang, is_short=True)
            links.append(f"{lang.upper()} Short: https://youtu.be/{vid}")
    return links



ALLOWED_FIX_FILES = {
    "scripts/01_generate_script.py",
    "scripts/02_generate_voice.py",
    "scripts/05_assemble_video.py",
    "scripts/06_upload_youtube.py",
    "scripts/make_thumbnail.py",
    "scripts/make_short.py",
    "scripts/run_kaggle_batch.py",
    "scripts/youtube_extras.py",
    "scripts/ab_tester.py",
    "run_episode.py",
    "ab_tester.py",
}


def fetch_failure_log_tail(repo: str, run_id: int, gh_tok: str) -> str:
    import io, re, zipfile
    try:
        req = urllib.request.Request(
            f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/logs",
            headers={"Authorization": f"Bearer {gh_tok}", "Accept": "application/vnd.github+json"},
        )
        zdata = urllib.request.urlopen(req, timeout=30).read()
        chunks = []
        with zipfile.ZipFile(io.BytesIO(zdata)) as zf:
            for n in zf.namelist():
                if n.endswith(".txt") and "system.txt" not in n:
                    lines = zf.read(n).decode("utf-8", errors="replace").splitlines()
                    text = "\n".join(re.sub(r"^\d{4}-\d{2}-\d{2}T[\d:.]+Z\s?", "", ln) for ln in lines[-80:])
                    if any(k in text for k in ("Traceback", "Error", "Exception", "process completed with exit code 1", "exit code 1")):
                        chunks.append(f"--- {n} ---\n{text[-2500:]}")
        return "\n\n".join(chunks[-2:])[-4500:]
    except Exception as e:
        print(f"[AUTOFIX] Could not fetch logs: {e}", flush=True)
        return ""


def _call_gemini_patch(prompt: str) -> dict | None:
    keys = [
        k.strip()
        for k in (
            os.environ.get("GEMINI_API_KEY", ""),
            os.environ.get("GEMINI_API_KEY_BACKUP", ""),
            os.environ.get("GEMINI_API_KEY_2", ""),
        )
        if k.strip()
    ]
    if not keys:
        return None
    for key in keys:
        for model in ("gemini-3.8-flash", "gemini-3.5-flash-lite"):
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
                payload = json.dumps({
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
                }).encode("utf-8")
                req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
                data = json.loads(urllib.request.urlopen(req, timeout=45).read().decode("utf-8"))
                txt = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                return json.loads(txt, strict=False)
            except Exception as e:
                print(f"[AUTOFIX] Gemini {model} skipped: {e}", flush=True)
    return None


def try_ai_autofix(repo: str, failed_run: dict, gh_tok: str) -> str:
    """Attempts a minimal, py_compile-verified patch via Gemini. Returns fix summary or empty string."""
    import py_compile, re
    tail = fetch_failure_log_tail(repo, failed_run["id"], gh_tok)
    if not tail:
        return ""

    # Only inspect allow-listed Python files referenced in the traceback
    mentioned = [f for f in sorted(ALLOWED_FIX_FILES) if Path(f).name in tail and Path(f).exists()]
    if not mentioned:
        print("[AUTOFIX] No allow-listed Python file referenced in failure log.", flush=True)
        return ""

    target_file = mentioned[0]
    src = Path(target_file).read_text(encoding="utf-8")
    # Limit context size safely for very large files (e.g. run_episode.py)
    snippet = src if len(src) <= 22000 else (src[:6000] + "\n...\n" + src[-14000:])

    prompt = f"""You are a conservative Python bug-fixer. Analyze this GitHub Actions failure traceback and propose a MINIMAL surgical fix ONLY if it is a clear code bug (NOT a quota limit, network outage, or missing secret).

ERROR LOG:
{tail}

FILE: {target_file}
SOURCE:
{snippet}

Return STRICT JSON ONLY:
- If NOT safely fixable by a small code edit, return: {{"fixable": false, "reason": "short explanation"}}
- If clearly fixable, return: {{"fixable": true, "old": "exact unique existing substring", "new": "minimal replacement substring", "reason": "1-sentence fix explanation"}}"""

    patch = _call_gemini_patch(prompt)
    if not isinstance(patch, dict) or not patch.get("fixable"):
        print(f"[AUTOFIX] Declined safe fix: {patch.get('reason', 'unknown') if isinstance(patch, dict) else 'no response'}", flush=True)
        return ""

    old_s, new_s = str(patch.get("old", "")), str(patch.get("new", ""))
    reason = str(patch.get("reason", "Auto-fix applied")).strip()
    if not old_s or old_s == new_s or src.count(old_s) != 1:
        print("[AUTOFIX] Rejected patch: 'old' substring did not match uniquely.", flush=True)
        return ""

    patched = src.replace(old_s, new_s, 1)
    tmp_path = Path("_autofix_check.py")
    tmp_path.write_text(patched, encoding="utf-8")
    try:
        py_compile.compile(str(tmp_path), doraise=True)
    except Exception as e:
        tmp_path.unlink(missing_ok=True)
        print(f"[AUTOFIX] Rejected patch (py_compile failed): {e}", flush=True)
        return ""
    tmp_path.unlink(missing_ok=True)

    Path(target_file).write_text(patched, encoding="utf-8")
    subprocess.run(["git", "config", "user.name", "github-actions[bot]"], check=False)
    subprocess.run(["git", "config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com"], check=False)
    subprocess.run(["git", "add", target_file], check=True)
    c_res = subprocess.run(["git", "commit", "-m", f"Auto-fix {target_file}: {reason[:70]}"], capture_output=True, text=True)
    if c_res.returncode != 0:
        return ""
    subprocess.run(["git", "pull", "--rebase", "origin", "main"], check=False)
    p_res = subprocess.run(["git", "push", "origin", "main"], capture_output=True, text=True)
    if p_res.returncode != 0:
        print(f"[AUTOFIX] git push failed: {p_res.stderr}", flush=True)
        return ""
    print(f"[AUTOFIX] Committed & pushed fix to {target_file}: {reason}", flush=True)
    return f"Auto-fixed `{target_file}`: {reason}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True)
    parser.add_argument("--workflow-file", required=True)
    parser.add_argument("--prefix", required=True, choices=["manhwa", "kahaanix"])
    args = parser.parse_args()

    gh_tok = os.environ.get("GH_TOKEN", "").strip()
    if not gh_tok:
        raise SystemExit("Missing GH_TOKEN.")

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    runs_url = f"https://api.github.com/repos/{args.repo}/actions/workflows/{args.workflow_file}/runs?per_page=15"
    runs = gh_api(runs_url, gh_tok).get("workflow_runs", [])
    today_runs = [r for r in runs if str(r.get("created_at", "")).startswith(today)]

    # 1. If any run today succeeded or is still active -> nothing to rescue!
    for r in today_runs:
        if r.get("status") in ("queued", "in_progress", "waiting"):
            print(f"[RESCUE] Run #{r['run_number']} is currently {r['status']} — skipping rescue.", flush=True)
            return
        if r.get("conclusion") == "success":
            print(f"[RESCUE] Run #{r['run_number']} already succeeded today ({today}) — no rescue needed!", flush=True)
            return

    failed_today = [r for r in today_runs if r.get("conclusion") in ("failure", "cancelled", "timed_out")]
    print(f"[RESCUE] No successful run today ({today}). Found {len(failed_today)} failed/cancelled run(s).", flush=True)

    # 2. Tier 1: Try uploading finished MP4s from today's Drive backup
    raw_drive = os.environ.get("GDRIVE_TOKEN", "").strip()
    if raw_drive and failed_today:
        try:
            drive = load_drive(raw_drive)
            root_id = find_drive_folder(drive, "YouTube-Backups")
            if root_id:
                dl_dir = Path("_rescue_dl")
                dl_dir.mkdir(exist_ok=True)
                for fr in failed_today:
                    folder_name = f"{args.prefix}-run-{fr['run_number']}"
                    fld_id = find_drive_folder(drive, folder_name, parent_id=root_id)
                    if not fld_id:
                        continue
                    files = drive.files().list(
                        q=f"'{fld_id}' in parents and trashed=false",
                        fields="files(id,name)",
                        pageSize=100,
                    ).execute().get("files", [])
                    if not any(f["name"].endswith(".mp4") for f in files):
                        print(f"[RESCUE] {folder_name} has no finished MP4s.", flush=True)
                        continue
                    print(f"[RESCUE] Found finished MP4s in YouTube-Backups/{folder_name}! Uploading directly...", flush=True)
                    if args.prefix == "manhwa":
                        links = try_upload_manhwa_from_drive(drive, files, dl_dir)
                    else:
                        links = try_upload_kahaanix_from_drive(drive, files, dl_dir)
                    if links:
                        msg = f"Rescued today's episode from **YouTube-Backups/{folder_name}**!\n" + "\n".join(links)
                        notify_discord(f"{args.prefix.title()} Auto-Rescue Uploaded!", "success", msg)
                        return
        except Exception as e:
            print(f"[RESCUE] Drive rescue error: {e}", flush=True)

    # 3. Tier 2: Trigger 1 automatic retry ONLY if fewer than 3 total attempts today
    if len(today_runs) >= 3:
        msg = f"Skipped automatic retry for **{args.prefix}** ({len(today_runs)} attempts already ran today without success). Please check GitHub Actions logs."
        print(f"[RESCUE] {msg}", flush=True)
        notify_discord(f"{args.prefix.title()} Auto-Rescue Needs Attention", "failure", msg)
        return

    # 3. Tier 3: Attempt a safe, py_compile-verified AI code fix before retrying
    fix_note = ""
    if failed_today:
        try:
            fix_note = try_ai_autofix(args.repo, failed_today[0], gh_tok)
        except Exception as e:
            print(f"[AUTOFIX] Unexpected error: {e}", flush=True)

    dispatch_url = f"https://api.github.com/repos/{args.repo}/actions/workflows/{args.workflow_file}/dispatches"
    gh_api(dispatch_url, gh_tok, method="POST", body={"ref": "main"})
    msg = f"No successful upload found for **{today}** (and no finished MP4s on Drive). Triggered **1 automatic rescue retry** of `{args.workflow_file}`."
    if fix_note:
        msg = f"**{fix_note}**\n\n" + msg
    print(f"[RESCUE] {msg}", flush=True)
    notify_discord(f"{args.prefix.title()} Auto-Rescue Retry Triggered", "started", msg)


if __name__ == "__main__":
    main()
