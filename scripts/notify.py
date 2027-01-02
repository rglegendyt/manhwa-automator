"""Send optional Telegram and/or rich Discord embed notifications for workflow completion/failure."""
import argparse
import json
import os
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def send_telegram(token: str, chat_id: str, message: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({
        "chat_id": chat_id,
        "text": message,
        "disable_web_page_preview": False,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        print(f"[NOTIFY] Telegram sent (HTTP {r.status})", flush=True)


def send_discord_embed(webhook_url: str, title: str, status: str, description: str) -> None:
    st_low = status.lower()
    if st_low == "started":
        color, icon = 0x3498DB, "🚀"
    elif st_low == "success":
        color, icon = 0x2ECC71, "✅"
    else:
        color, icon = 0xE74C3C, "❌"
    embed = {
        "title": f"{icon} {title}",
        "description": description[:4000] or f"Status: **{status.upper()}**",
        "color": color,
        "footer": {"text": f"Status: {status.upper()}"},
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
    payload = json.dumps({"embeds": [embed]}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "YouTubeAutoNotifier/1.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        print(f"[NOTIFY] Discord embed sent (HTTP {r.status})", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--title", default="Workflow Update")
    parser.add_argument("--status", default="success")
    parser.add_argument("--message", default="")
    parser.add_argument("--links-file", default="")
    args = parser.parse_args()

    body_lines = []
    if args.message:
        body_lines.append(args.message)
    if args.links_file and Path(args.links_file).exists():
        extra = Path(args.links_file).read_text(encoding="utf-8").strip()
        if extra:
            body_lines.append(extra)
    desc = "\n".join(body_lines).strip()
    plain_msg = f"[{args.status.upper()}] {args.title}\n{desc}".strip()

    tg_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    dc_hook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()

    sent_any = False
    if tg_token and tg_chat:
        try:
            send_telegram(tg_token, tg_chat, plain_msg)
            sent_any = True
        except Exception as e:
            print(f"[NOTIFY] Telegram failed: {e}", flush=True)
    if dc_hook:
        try:
            send_discord_embed(dc_hook, args.title, args.status, desc)
            sent_any = True
        except Exception as e:
            print(f"[NOTIFY] Discord failed: {e}", flush=True)
    if not sent_any:
        print("[NOTIFY] No Telegram/Discord secrets configured — skipping.", flush=True)


if __name__ == "__main__":
    main()
