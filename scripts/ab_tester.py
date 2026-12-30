"""Automated YouTube A/B Title & Thumbnail Tester (persists state in ab_tests.json).

Lifecycle per uploaded video (advances once meaningful traffic arrives):
  1. Phase 'testing_a': Uploaded with Variant A (title_a + thumb_a).
     -> Waits until >= MIN_HOURS_PER_PHASE AND >= MIN_VIEWS_TO_SWAP views before switching to Variant B.
  2. Phase 'testing_b': Running with Variant B for >= MIN_HOURS_PER_PHASE.
     -> Picks winner by weighted score (views + watch-minutes), keeps winner live, deletes losing thumbnail.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

MIN_HOURS_PER_PHASE = 18.0
MIN_VIEWS_TO_SWAP = 50


def _load_yt(token_path: Path):
    info = json.loads(token_path.read_text(encoding="utf-8"))
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
        token_path.write_text(creds.to_json(), encoding="utf-8")
    return build("youtube", "v3", credentials=creds)


def _load_analytics(token_path: Path):
    info = json.loads(token_path.read_text(encoding="utf-8"))
    creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
    if not creds.valid and creds.refresh_token:
        creds.refresh(Request())
    return build("youtubeAnalytics", "v2", credentials=creds)


def _fetch_watch_minutes(ya, video_id: str) -> float:
    if not ya:
        return 0.0
    try:
        end_d = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        resp = ya.reports().query(
            ids="channel==MINE",
            startDate="2025-01-01",
            endDate=end_d,
            metrics="estimatedMinutesWatched",
            filters=f"video=={video_id}",
        ).execute()
        rows = resp.get("rows", [])
        if rows and rows[0]:
            return float(rows[0][0])
    except Exception as e:
        print(f"[AB] Analytics watch-time skipped for {video_id}: {e}", flush=True)
    return 0.0


def _fetch_views(yt, video_id: str) -> int:
    resp = yt.videos().list(part="statistics", id=video_id).execute()
    items = resp.get("items", [])
    if not items:
        return 0
    return int(items[0].get("statistics", {}).get("viewCount", 0))


def _update_title(yt, video_id: str, new_title: str) -> None:
    resp = yt.videos().list(part="snippet", id=video_id).execute()
    items = resp.get("items", [])
    if not items:
        return
    snippet = items[0]["snippet"]
    snippet["title"] = new_title[:100]
    yt.videos().update(part="snippet", body={"id": video_id, "snippet": snippet}).execute()


def _set_thumbnail(yt, video_id: str, thumb_path: Path) -> None:
    if thumb_path.exists():
        yt.thumbnails().set(videoId=video_id, media_body=MediaFileUpload(str(thumb_path))).execute()


def _hours_since(iso_ts: str) -> float:
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
    except Exception:
        return 999.0


def load_state(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_state(path: Path, tests: list[dict]) -> None:
    path.write_text(json.dumps(tests, indent=2, ensure_ascii=False), encoding="utf-8")


def register_test(
    state_path: Path,
    video_id: str,
    lang: str,
    title_a: str,
    title_b: str,
    thumb_a: str,
    thumb_b: str,
) -> None:
    if not video_id or not title_b or title_a.strip() == title_b.strip():
        print(f"[AB] Skipping register for {video_id} (no distinct Variant B).", flush=True)
        return
    tests = load_state(state_path)
    tests = [t for t in tests if t.get("video_id") != video_id]
    tests.append({
        "video_id": video_id,
        "lang": lang,
        "phase": "testing_a",
        "phase_started_at": datetime.now(timezone.utc).isoformat(),
        "title_a": title_a[:100],
        "title_b": title_b[:100],
        "thumb_a": thumb_a,
        "thumb_b": thumb_b,
        "views_a": 0,
        "views_b": 0,
    })
    save_state(state_path, tests)
    print(f"[AB] Registered A/B test for https://youtu.be/{video_id} ({lang})", flush=True)


def run_evaluate(state_path: Path, token_hi: Path, token_en: Path, force: bool = False) -> None:
    tests = load_state(state_path)
    if not tests:
        print("[AB] No active A/B tests.", flush=True)
        return

    yt_clients = {}
    ya_clients = {}
    for lang, tok in (("hi", token_hi), ("en", token_en)):
        if tok and tok.exists() and tok.stat().st_size > 10:
            try:
                yt_clients[lang] = _load_yt(tok)
            except Exception as e:
                print(f"[AB] Could not init YT client for {lang}: {e}", flush=True)
            try:
                ya_clients[lang] = _load_analytics(tok)
            except Exception as e:
                print(f"[AB] Analytics client unavailable for {lang}: {e}", flush=True)

    kept = []
    for t in tests:
        if t.get("phase") == "done":
            continue
        vid = t.get("video_id", "")
        lang = t.get("lang", "hi")
        yt = yt_clients.get(lang)
        if not yt:
            kept.append(t)
            continue

        elapsed = _hours_since(t.get("phase_started_at", ""))
        if not force and elapsed < MIN_HOURS_PER_PHASE:
            print(f"[AB] {vid} ({t['phase']}): {elapsed:.1f}h elapsed (< {MIN_HOURS_PER_PHASE}h), waiting.", flush=True)
            kept.append(t)
            continue

        try:
            if t["phase"] == "testing_a":
                views_a = _fetch_views(yt, vid)
                # Do not blindly swap titles/thumbnails on zero-traffic videos (no statistical signal)
                if not force and views_a < MIN_VIEWS_TO_SWAP:
                    print(f"[AB] {vid} (testing_a): {views_a} views (< {MIN_VIEWS_TO_SWAP}), keeping Variant A until traffic arrives.", flush=True)
                    kept.append(t)
                    continue
                watch_a = _fetch_watch_minutes(ya_clients.get(lang), vid)
                _update_title(yt, vid, t["title_b"])
                if t.get("thumb_b"):
                    _set_thumbnail(yt, vid, Path(t["thumb_b"]))
                t["views_a"] = views_a
                t["watch_a"] = round(watch_a, 2)
                t["phase"] = "testing_b"
                t["phase_started_at"] = datetime.now(timezone.utc).isoformat()
                print(f"[AB] {vid}: Variant A got {views_a} views / {watch_a:.1f} watch-min -> switched LIVE to Variant B!", flush=True)
                kept.append(t)

            elif t["phase"] == "testing_b":
                total_views = _fetch_views(yt, vid)
                total_watch = _fetch_watch_minutes(ya_clients.get(lang), vid)
                views_a = int(t.get("views_a", 0))
                watch_a = float(t.get("watch_a", 0.0))
                views_b = max(0, total_views - views_a)
                watch_b = max(0.0, total_watch - watch_a)
                score_a = views_a * 0.4 + watch_a * 0.6
                score_b = views_b * 0.4 + watch_b * 0.6
                winner = "B" if score_b >= score_a else "A"
                print(f"[AB] {vid} scores: A={score_a:.2f} ({views_a}v, {watch_a:.1f}m) vs B={score_b:.2f} ({views_b}v, {watch_b:.1f}m)", flush=True)

                if winner == "A":
                    _update_title(yt, vid, t["title_a"])
                    if t.get("thumb_a"):
                        _set_thumbnail(yt, vid, Path(t["thumb_a"]))
                    lose_thumb = t.get("thumb_b", "")
                    win_title = t["title_a"]
                else:
                    lose_thumb = t.get("thumb_a", "")
                    win_title = t["title_b"]

                if lose_thumb:
                    lp = Path(lose_thumb)
                    if lp.exists():
                        lp.unlink(missing_ok=True)
                        print(f"[AB] Deleted losing thumbnail: {lp}", flush=True)

                print(f"[AB] {vid} DONE! A={views_a} views vs B={views_b} views -> WINNER: {winner} ('{win_title}')!", flush=True)
        except Exception as e:
            print(f"[AB] Warning on {vid}: {e}", flush=True)
            kept.append(t)

    save_state(state_path, kept)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_reg = sub.add_parser("register")
    p_reg.add_argument("--state", default="ab_tests.json")
    p_reg.add_argument("--video-id", required=True)
    p_reg.add_argument("--lang", required=True, choices=["hi", "en"])
    p_reg.add_argument("--title-a", required=True)
    p_reg.add_argument("--title-b", required=True)
    p_reg.add_argument("--thumb-a", default="")
    p_reg.add_argument("--thumb-b", default="")

    p_eval = sub.add_parser("evaluate")
    p_eval.add_argument("--state", default="ab_tests.json")
    p_eval.add_argument("--token-hi", default="secrets/yt_token_hi.json")
    p_eval.add_argument("--token-en", default="secrets/yt_token_en.json")
    p_eval.add_argument("--force", action="store_true")

    args = parser.parse_args()
    if args.cmd == "register":
        register_test(Path(args.state), args.video_id, args.lang, args.title_a, args.title_b, args.thumb_a, args.thumb_b)
    elif args.cmd == "evaluate":
        run_evaluate(Path(args.state), Path(args.token_hi), Path(args.token_en), force=args.force)


if __name__ == "__main__":
    main()
