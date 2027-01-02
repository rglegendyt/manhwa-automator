"""Create a 30-45s vertical (1080x1920) YouTube Short from a rendered manhwa episode."""
import argparse
import json
import re
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            return ImageFont.truetype(c, size)
    return ImageFont.load_default()


def probe_duration(video_path: Path) -> float:
    res = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video_path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(res.stdout.strip())


def pick_best_slice(data: dict, total_dur: float, min_s: float = 36.0, max_s: float = 52.0, mode: str = "best") -> tuple[float, float]:
    """Select the highest-impact 36-52s contiguous scene window snapped to scene boundaries."""
    if total_dur <= max_s:
        return 0.0, total_dur

    scenes = data.get("scenes", [])
    if not scenes or not all("duration" in sc for sc in scenes):
        return 0.0, min(44.0, total_dur)

    high_kw = (
        "system", "crore", "lakh", "billion", "million", "ceo", "boss", "owner",
        "betray", "fired", "revenge", "secret", "shock", "power", "king", "karma",
        "expos", "twist", "trap", "slap", "kneel", "divorce", "debt", "empire",
        "awaken", "vault", "auction", "truth", "humiliat", "destroy", "arrest",
    )

    offset = float(data.get("cold_open_sec", 0.0))
    timeline = []
    cursor = offset
    n_total = len(scenes)
    for idx, sc in enumerate(scenes):
        d = float(sc["duration"])
        score = 0.0
        if sc.get("type") == "hero_i2v":
            score += 4.0
        if sc.get("system_ui"):
            score += 3.0
        if sc.get("sfx"):
            score += 1.0
        if sc.get("motion") == "shake_zoom":
            score += 2.0
        narr = str(sc.get("narration", "")).lower()
        kw_hits = sum(1 for k in high_kw if k in narr)
        score += min(6.0, kw_hits * 1.5)
        if "?" in narr or "!" in narr:
            score += 1.0
        # Avoid dragging the slow ending/outro into the Short
        if n_total > 4 and idx == n_total - 1:
            score -= 4.0
        timeline.append((cursor, cursor + d, score))
        cursor += d

    n_sc = len(timeline)
    if mode == "hook":
        idx_range = range(0, max(1, int(n_sc * 0.40)))
    elif mode == "twist":
        idx_range = range(max(0, int(n_sc * 0.50)), n_sc)
    else:
        # Search whole episode except very last outro scene
        idx_range = range(0, max(1, n_sc - 1) if n_sc > 4 else n_sc)

    fallback_start = offset if mode != "twist" else max(offset, total_dur * 0.55)
    best = (-999.0, fallback_start, min(44.0, total_dur))  # (score, start, dur)
    for i in idx_range:
        start = timeline[i][0]
        if start + min_s > total_dur:
            continue
        win_score = 0.0
        if mode in ("best", "hook") and i <= 1:
            win_score += 1.5
        # Reward windows starting on a punchy high-energy scene
        if timeline[i][2] >= 3.0:
            win_score += 2.5
        for j in range(i, len(timeline)):
            end = timeline[j][1]
            dur = end - start
            win_score += timeline[j][2]
            if min_s <= dur <= max_s:
                # Mild preference for ~40-48s completion sweet spot
                pacing_bonus = 1.5 if 38.0 <= dur <= 48.0 else 0.0
                cand_score = win_score + pacing_bonus
                if cand_score > best[0]:
                    best = (cand_score, start, dur)
            elif dur > max_s:
                if best[0] < -900.0:
                    best = (win_score, start, max_s)
                break

    start_s = max(0.0, min(best[1], total_dur - min_s))
    dur_s = min(max(best[2], min_s), max_s, total_dur - start_s)
    return start_s, dur_s


_SHORT_HL_WORDS = {
    "system", "crore", "lakh", "billionaire", "millionaire", "ceo", "boss",
    "owner", "betrayed", "fired", "revenge", "secret", "shocked", "power",
    "level", "king", "shadow", "karma", "exposed", "twist", "trap", "slap",
    "kneel", "empire", "debt", "divorce", "vault", "truth",
}


def _fmt_ass_ts(sec: float) -> str:
    h, rem = divmod(max(0.0, sec), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


def _chunk_words_balanced(words: list[str], max_words: int = 4) -> list[str]:
    n = len(words)
    if n == 0:
        return []
    if n <= max_words:
        return [" ".join(words)]
    num_chunks = (n + max_words - 1) // max_words
    base, rem = divmod(n, num_chunks)
    out, idx = [], 0
    for ci in range(num_chunks):
        sz = base + (1 if ci < rem else 0)
        out.append(" ".join(words[idx : idx + sz]))
        idx += sz
    return out


def _highlight_short_chunk(text: str) -> str:
    out = []
    for w in text.replace("{", "(").replace("}", ")").split():
        cw = re.sub(r"[^a-zA-Z0-9$₹]", "", w).lower()
        if cw in _SHORT_HL_WORDS or any(c.isdigit() for c in w) or "$" in w or "₹" in w:
            out.append(r"{\c&H0038DEFF&}" + w + r"{\c&H00FFFFFF&}")
        else:
            out.append(w)
    return " ".join(out)


def write_short_ass(data: dict, start_s: float, dur_s: float, out_ass: Path) -> None:
    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        "Style: Pop,DejaVu Sans,60,&H00FFFFFF,&H0000DCFF,&H00000000,&H90000000,-1,0,0,0,100,100,0,0,1,6,3,2,80,80,475,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    cursor = float(data.get("cold_open_sec", 0.0))
    end_s = start_s + dur_s
    for sc in data.get("scenes", []):
        sd = float(sc.get("duration", 0.0))
        sc_start, sc_end = cursor, cursor + sd
        cursor += sd
        ov_start = max(sc_start, start_s)
        ov_end = min(sc_end, end_s)
        if ov_end <= ov_start:
            continue
        words = str(sc.get("narration", "")).split()
        if not words:
            continue
        chunks = _chunk_words_balanced(words, max_words=4)
        weights = [max(4, len(c)) for c in chunks]
        total_w = float(sum(weights))
        span = ov_end - ov_start
        cur_t = ov_start - start_s
        for ci, (ch, w_len) in enumerate(zip(chunks, weights)):
            step = span * (w_len / total_w)
            st = cur_t
            en = min(dur_s, (ov_end - start_s) if ci == len(chunks) - 1 else (st + step))
            cur_t = en
            events.append(f"Dialogue: 0,{_fmt_ass_ts(st)},{_fmt_ass_ts(en)},Pop,,0,0,0,,{_highlight_short_chunk(ch)}")
    out_ass.parent.mkdir(parents=True, exist_ok=True)
    out_ass.write_text(header + "\n".join(events) + "\n", encoding="utf-8")


def create_short_overlay(out_png: Path, lang: str = "en", mode: str = "best") -> None:
    W, H = 1080, 1920
    canvas = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(canvas)

    if mode == "hook":
        top_text = "WATCH WHAT HAPPENS" if lang == "en" else "SHURU SE DEKHO"
    else:
        top_text = "WAIT FOR THE TWIST" if lang == "en" else "END TAK DEKHO"
    bot_text = "FULL EPISODE IN DESCRIPTION" if lang == "en" else "FULL VIDEO DESCRIPTION MEIN"
    f_top = load_font(54)
    f_bot = load_font(34)

    # Top glowing pill banner cleanly above foreground frame (y=260..370)
    tb = draw.textbbox((0, 0), top_text, font=f_top)
    tw, th = (tb[2] - tb[0]) + 68, (tb[3] - tb[1]) + 32
    tx0, ty0 = (W - tw) // 2, 260

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.rounded_rectangle([(tx0, ty0), (tx0 + tw, ty0 + th)], radius=20, outline=(0, 229, 255, 210), width=10)
    glow = glow.filter(ImageFilter.GaussianBlur(12))
    canvas = Image.alpha_composite(canvas, glow)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([(tx0, ty0), (tx0 + tw, ty0 + th)], radius=20, fill=(6, 18, 36, 230), outline=(0, 229, 255, 255), width=4)
    draw.text(((W - (tb[2] - tb[0])) // 2, ty0 + 12), top_text, fill=(255, 232, 80, 255), font=f_top, stroke_width=3, stroke_fill=(0, 0, 0, 255))

    # Subtle accent borders framing the 1080x720 centered foreground (y=600..1320)
    draw.rectangle([(0, 594), (W, 600)], fill=(0, 229, 255, 230))
    draw.rectangle([(0, 1320), (W, 1326)], fill=(255, 214, 48, 230))

    # Compact bottom CTA bar cleanly above YouTube Shorts UI overlay (y=1510..1580)
    bb = draw.textbbox((0, 0), bot_text, font=f_bot)
    bw, bh = (bb[2] - bb[0]) + 56, (bb[3] - bb[1]) + 26
    bx0, by0 = (W - bw) // 2, 1510
    draw.rounded_rectangle([(bx0, by0), (bx0 + bw, by0 + bh)], radius=16, fill=(0, 0, 0, 205), outline=(255, 222, 48, 240), width=3)
    draw.text(((W - (bb[2] - bb[0])) // 2, by0 + 10), bot_text, fill=(255, 255, 255, 255), font=f_bot)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png, "PNG")


def make_short(episode_dir: Path, out_mp4: Path, lang: str = "en", mode: str = "best") -> Path:
    src_mp4 = episode_dir / "output" / f"final_{episode_dir.name}.mp4"
    if not src_mp4.exists():
        raise FileNotFoundError(f"Rendered video not found: {src_mp4}")

    data = json.loads((episode_dir / "episode.json").read_text(encoding="utf-8"))
    total_dur = probe_duration(src_mp4)
    start_s, dur_s = pick_best_slice(data, total_dur, mode=mode)

    overlay_png = episode_dir / "output" / "_tmp" / f"short_overlay_{lang}_{mode}.png"
    create_short_overlay(overlay_png, lang=lang, mode=mode)
    short_ass = episode_dir / "output" / "_tmp" / f"short_{lang}_{mode}.ass"
    write_short_ass(data, start_s, dur_s, short_ass)
    ass_esc = short_ass.as_posix().replace(":", r"\:")

    # Larger crisp 1080x720 (3:2 gentle crop) foreground over fast dark bokeh background for big mobile impact
    vf = (
        "[0:v]split=2[bg][fg];"
        "[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,boxblur=16:4,eq=brightness=-0.22:saturation=0.95,scale=1080:1920[bg2];"
        "[fg]scale=-2:720:force_original_aspect_ratio=increase,crop=1080:720[fg2];"
        "[bg2][fg2]overlay=(W-w)/2:(H-h)/2[base];"
        f"[base][1:v]overlay=0:0,ass='{ass_esc}',format=yuv420p[vout]"
    )
    fade_out_st = max(0.2, dur_s - 0.40)
    af = f"afade=t=in:st=0:d=0.15,afade=t=out:st={fade_out_st:.2f}:d=0.40,loudnorm=I=-14:TP=-1.0:LRA=9,aresample=44100"

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{start_s:.2f}",
        "-t",
        f"{dur_s:.2f}",
        "-i",
        str(src_mp4),
        "-i",
        str(overlay_png),
        "-filter_complex",
        vf,
        "-map",
        "[vout]",
        "-map",
        "0:a",
        "-af",
        af,
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "21",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    print(f"[SHORT] Slicing BEST window {episode_dir.name} ({start_s:.1f}s -> {start_s + dur_s:.1f}s, {dur_s:.1f}s)...", flush=True)
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg short failed:\n{res.stderr[-1200:]}")
    print(f"[SHORT] Saved {out_mp4} ({out_mp4.stat().st_size // 1024} KB)", flush=True)
    return out_mp4


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    parser.add_argument("--lang", default="en", choices=["hi", "en"])
    parser.add_argument("--out", required=True)
    parser.add_argument("--mode", default="best", choices=["best", "hook", "twist"])
    args = parser.parse_args()
    ep_dir = Path(__file__).resolve().parent.parent / "episodes" / args.episode
    make_short(ep_dir, Path(args.out), lang=args.lang, mode=args.mode)


if __name__ == "__main__":
    main()
