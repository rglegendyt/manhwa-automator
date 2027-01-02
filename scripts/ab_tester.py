"""Automated YouTube A/B Title & Thumbnail Tester (persists state in ab_tests.json).

Lifecycle per uploaded video (fair rate-based comparison, waits for real views!):
  1. Phase 'testing_a': Uploaded with Variant A (title_a + thumb_a).
     -> Waits until (>= min_hours AND >= min_views) OR >= max_hours before switching to Variant B.
  2. Phase 'testing_b': Running with Variant B.
     -> Waits until (>= min_hours AND >= min_views gained on B) OR >= max_hours.
     -> Compares hourly rates (views/hr & watch-min/hr), keeps winner live, prunes losing thumbnail,
        and records winner/inconclusive status cleanly (never declares a fake winner on 0-1 views!).
"""
import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

MIN_HOURS_PER_PHASE = float(os.environ.get("AB_TEST_HOURS", "48"))
MIN_VIEWS_PER_PHASE = int(os.environ.get("AB_TEST_MIN_VIEWS", "30"))
MAX_HOURS_PER_PHASE = float(os.environ.get("AB_TEST_MAX_HOURS", "168"))
MAX_HISTORY = 30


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


def _hours_since(iso_ts: str, now: datetime | None = None) -> float:
    ref = now or datetime.now(timezone.utc)
    try:
        dt = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
        return max(0.01, (ref - dt).total_seconds() / 3600.0)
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
    path.write_text(json.dumps(tests[-MAX_HISTORY:], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def register_test(
    state_path: Path,
    video_id: str,
    lang: str,
    title_a: str,
    title_b: str,
    thumb_a: str,
    thumb_b: str,
    min_hours: float = MIN_HOURS_PER_PHASE,
    min_views: int = MIN_VIEWS_PER_PHASE,
    max_hours: float = MAX_HOURS_PER_PHASE,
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
        "min_hours": min_hours,
        "min_views": min_views,
        "max_hours": max_hours,
        "title_a": title_a[:100],
        "title_b": title_b[:100],
        "thumb_a": thumb_a,
        "thumb_b": thumb_b,
        "views_a": 0,
        "views_b": 0,
    })
    save_state(state_path, tests)
    print(f"[AB] Registered A/B test for https://youtu.be/{video_id} ({lang}, wait>={min_hours:.0f}h & >={min_views}v, cap={max_hours:.0f}h)", flush=True)


def evaluate_list(
    tests: list[dict],
    yt_clients: dict,
    ya_clients: dict,
    min_hours: float = MIN_HOURS_PER_PHASE,
    min_views: int = MIN_VIEWS_PER_PHASE,
    max_hours: float = MAX_HOURS_PER_PHASE,
    force: bool = False,
    now: datetime | None = None,
) -> list[dict]:
    ref_now = now or datetime.now(timezone.utc)
    updated: list[dict] = []
    for t in tests:
        phase = t.get("phase", "")
        if phase in ("done", "inconclusive"):
            updated.append(t)
            continue
        vid = t.get("video_id", "")
        lang = t.get("lang", "hi")
        yt = yt_clients.get(lang)
        if not yt:
            updated.append(t)
            continue

        t_min_h = float(t.get("min_hours") or min_hours)
        t_min_v = int(t.get("min_views") if t.get("min_views") is not None else min_views)
        t_max_h = float(t.get("max_hours") or max_hours)
        elapsed = _hours_since(t.get("phase_started_at", ""), ref_now)
        hit_cap = elapsed >= t_max_h

        if not force and elapsed < t_min_h:
            print(f"[AB] {vid} ({phase}): {elapsed:.1f}h elapsed (< {t_min_h:.0f}h), waiting.", flush=True)
            updated.append(t)
            continue

        try:
            if phase == "testing_a":
                views_a = _fetch_views(yt, vid)
                if not force and views_a < t_min_v and not hit_cap:
                    print(f"[AB] {vid} (testing_a): {views_a}/{t_min_v} views ({elapsed:.1f}h / cap {t_max_h:.0f}h), waiting for real views.", flush=True)
                    updated.append(t)
                    continue
                watch_a = _fetch_watch_minutes(ya_clients.get(lang), vid)
                _update_title(yt, vid, t["title_b"])
                if t.get("thumb_b"):
                    _set_thumbnail(yt, vid, Path(t["thumb_b"]))
                t["views_a"] = views_a
                t["watch_a"] = round(watch_a, 2)
                t["hours_a"] = round(elapsed, 2)
                t["sample_ok_a"] = bool(views_a >= t_min_v)
                t["phase"] = "testing_b"
                t["phase_started_at"] = ref_now.isoformat()
                note = "real views reached" if t["sample_ok_a"] else f"max {t_max_h:.0f}h cap hit"
                print(f"[AB] {vid}: Variant A got {views_a}v / {watch_a:.1f}m in {elapsed:.1f}h ({note}) -> switched LIVE to Variant B!", flush=True)
                updated.append(t)

            elif phase == "testing_b":
                total_views = _fetch_views(yt, vid)
                views_a = int(t.get("views_a", 0))
                views_b = max(0, total_views - views_a)
                if not force and views_b < t_min_v and not hit_cap:
                    print(f"[AB] {vid} (testing_b): +{views_b}/{t_min_v} views ({elapsed:.1f}h / cap {t_max_h:.0f}h), waiting for real views.", flush=True)
                    updated.append(t)
                    continue

                total_watch = _fetch_watch_minutes(ya_clients.get(lang), vid)
                watch_a = float(t.get("watch_a", 0.0))
                watch_b = max(0.0, total_watch - watch_a)
                hours_a = max(1.0, float(t.get("hours_a") or t_min_h))
                hours_b = max(1.0, elapsed)
                sample_a = bool(t.get("sample_ok_a") if t.get("sample_ok_a") is not None else (views_a >= t_min_v))
                sample_b = bool(views_b >= t_min_v)

                # Fair hourly rate comparison (no bias if Variant A ran longer than Variant B!)
                vph_a = views_a / hours_a
                vph_b = views_b / hours_b
                wph_a = watch_a / hours_a
                wph_b = watch_b / hours_b
                score_a = round(vph_a * 0.4 + wph_a * 0.6, 4)
                score_b = round(vph_b * 0.4 + wph_b * 0.6, 4)

                if sample_a and sample_b:
                    winner = "B" if score_b > score_a else "A"
                    final_phase, reason = "done", "real_views"
                elif sample_b and not sample_a:
                    winner, final_phase, reason = "B", "done", "only_b_qualified"
                elif sample_a and not sample_b:
                    winner, final_phase, reason = "A", "done", "only_a_qualified"
                else:
                    # Neither hit minimum real views — keep Variant A cleanly without pretending we have a real winner
                    winner, final_phase, reason = "A", "inconclusive", "inconclusive_low_views"

                print(
                    f"[AB] {vid} ({reason}): A={score_a:.3f}/h ({views_a}v/{hours_a:.1f}h, {watch_a:.1f}m) "
                    f"vs B={score_b:.3f}/h ({views_b}v/{hours_b:.1f}h, {watch_b:.1f}m) -> {winner}",
                    flush=True,
                )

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

                t["views_b"] = views_b
                t["watch_b"] = round(watch_b, 2)
                t["hours_b"] = round(elapsed, 2)
                t["sample_ok_a"] = sample_a
                t["sample_ok_b"] = sample_b
                t["score_a_per_hr"] = score_a
                t["score_b_per_hr"] = score_b
                t["phase"] = final_phase
                t["winner"] = winner
                t["winner_title"] = win_title
                t["winner_reason"] = reason
                t["finished_at"] = ref_now.isoformat()
                updated.append(t)
        except Exception as e:
            print(f"[AB] Warning on {vid}: {e}", flush=True)
            updated.append(t)
    return updated


def run_evaluate(
    state_path: Path,
    token_hi: Path,
    token_en: Path,
    min_hours: float = MIN_HOURS_PER_PHASE,
    min_views: int = MIN_VIEWS_PER_PHASE,
    max_hours: float = MAX_HOURS_PER_PHASE,
    force: bool = False,
) -> None:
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

    updated = evaluate_list(
        tests,
        yt_clients,
        ya_clients,
        min_hours=min_hours,
        min_views=min_views,
        max_hours=max_hours,
        force=force,
    )
    save_state(state_path, updated)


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
    p_reg.add_argument("--min-hours", type=float, default=MIN_HOURS_PER_PHASE)
    p_reg.add_argument("--min-views", type=int, default=MIN_VIEWS_PER_PHASE)
    p_reg.add_argument("--max-hours", type=float, default=MAX_HOURS_PER_PHASE)

    p_eval = sub.add_parser("evaluate")
    p_eval.add_argument("--state", default="ab_tests.json")
    p_eval.add_argument("--token-hi", default="secrets/yt_token_hi.json")
    p_eval.add_argument("--token-en", default="secrets/yt_token_en.json")
    p_eval.add_argument("--min-hours", type=float, default=MIN_HOURS_PER_PHASE)
    p_eval.add_argument("--min-views", type=int, default=MIN_VIEWS_PER_PHASE)
    p_eval.add_argument("--max-hours", type=float, default=MAX_HOURS_PER_PHASE)
    p_eval.add_argument("--force", action="store_true")

    args = parser.parse_args()
    if args.cmd == "register":
        register_test(
            Path(args.state), args.video_id, args.lang, args.title_a, args.title_b, args.thumb_a, args.thumb_b,
            min_hours=args.min_hours, min_views=args.min_views, max_hours=args.max_hours,
        )
    elif args.cmd == "evaluate":
        run_evaluate(
            Path(args.state), Path(args.token_hi), Path(args.token_en),
            min_hours=args.min_hours, min_views=args.min_views, max_hours=args.max_hours, force=args.force,
        )


if __name__ == "__main__":
    main()
