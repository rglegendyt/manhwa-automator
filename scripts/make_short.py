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


def pick_best_slice(data: dict, total_dur: float, min_s: float = 30.0, max_s: float = 45.0, mode: str = "best") -> tuple[float, float]:
    """Select the highest-impact 30-45s contiguous scene window."""
    if total_dur <= max_s:
        return 0.0, total_dur

    scenes = data.get("scenes", [])
    if not scenes or not all("duration" in sc for sc in scenes):
        return 0.0, min(40.0, total_dur)

    # Offset by cold_open_sec so Short aligns with actual scene narration in final MP4
    offset = float(data.get("cold_open_sec", 0.0))
    timeline = []
    cursor = offset
    for sc in scenes:
        d = float(sc["duration"])
        score = 0
        if sc.get("type") == "hero_i2v":
            score += 4
        if sc.get("system_ui"):
            score += 3
        if sc.get("sfx"):
            score += 1
        if sc.get("motion") == "shake_zoom":
            score += 2
        timeline.append((cursor, cursor + d, score))
        cursor += d

    n_sc = len(timeline)
    if mode == "hook":
        idx_range = range(0, max(1, int(n_sc * 0.40)))
    elif mode == "twist":
        idx_range = range(max(0, int(n_sc * 0.50)), n_sc)
    else:
        idx_range = range(n_sc)

    fallback_start = offset if mode != "twist" else max(offset, total_dur * 0.55)
    best = (-1, fallback_start, min(40.0, total_dur))  # (score, start, dur)
    for i in idx_range:
        start = timeline[i][0]
        if start + min_s > total_dur:
            continue
        win_score = 0
        if mode in ("best", "hook") and i <= 1:
            win_score += 2
        for j in range(i, len(timeline)):
            end = timeline[j][1]
            dur = end - start
            win_score += timeline[j][2]
            if min_s <= dur <= max_s:
                if win_score > best[0]:
                    best = (win_score, start, dur)
            elif dur > max_s:
                if best[0] < 0:
                    best = (win_score, start, max_s)
                break

    start_s = max(0.0, min(best[1], total_dur - min_s))
    dur_s = min(max(best[2], min_s), max_s, total_dur - start_s)
    return start_s, dur_s


_SHORT_HL_WORDS = {
    "system", "crore", "lakh", "billionaire", "millionaire", "ceo", "boss",
    "owner", "betrayed", "fired", "revenge", "secret", "shocked", "power",
    "level", "king", "shadow", "karma", "exposed", "twist", "trap",
}


def _fmt_ass_ts(sec: float) -> str:
    h, rem = divmod(max(0.0, sec), 3600)
    m, s = divmod(rem, 60)
    return f"{int(h)}:{int(m):02d}:{s:05.2f}"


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
        "Style: Pop,DejaVu Sans,58,&H00FFFFFF,&H0000DCFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,5,3,2,70,70,380,1\n\n"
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
        chunks = [" ".join(words[i : i + 4]) for i in range(0, len(words), 4)]
        span = ov_end - ov_start
        step = span / max(1, len(chunks))
        for ci, ch in enumerate(chunks):
            st = (ov_start - start_s) + ci * step
            en = min(dur_s, st + step)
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
    f_top = load_font(56)
    f_bot = load_font(38)

    # Top glowing pill banner
    tb = draw.textbbox((0, 0), top_text, font=f_top)
    tw, th = (tb[2] - tb[0]) + 72, (tb[3] - tb[1]) + 34
    tx0, ty0 = (W - tw) // 2, 220

    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.rounded_rectangle([(tx0, ty0), (tx0 + tw, ty0 + th)], radius=20, outline=(0, 229, 255, 220), width=12)
    glow = glow.filter(ImageFilter.GaussianBlur(12))
    canvas = Image.alpha_composite(canvas, glow)

    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([(tx0, ty0), (tx0 + tw, ty0 + th)], radius=20, fill=(6, 18, 36, 225), outline=(0, 229, 255, 255), width=4)
    draw.text(((W - (tb[2] - tb[0])) // 2, ty0 + 12), top_text, fill=(255, 232, 80, 255), font=f_top, stroke_width=3, stroke_fill=(0, 0, 0, 255))

    # Bottom CTA bar
    bb = draw.textbbox((0, 0), bot_text, font=f_bot)
    bw, bh = (bb[2] - bb[0]) + 64, (bb[3] - bb[1]) + 30
    bx0, by0 = (W - bw) // 2, 1610
    draw.rounded_rectangle([(bx0, by0), (bx0 + bw, by0 + bh)], radius=16, fill=(0, 0, 0, 200), outline=(255, 222, 48, 255), width=3)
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

    # Vertical 9:16 layout: blurred full-bleed background + crisp centered foreground slice
    vf = (
        "[0:v]split=2[bg][fg];"
        "[bg]scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,boxblur=24:6,eq=brightness=-0.18[bg2];"
        "[fg]scale=1080:-2:force_original_aspect_ratio=decrease[fg2];"
        "[bg2][fg2]overlay=(W-w)/2:(H-h)/2[base];"
        f"[base][1:v]overlay=0:0,ass='{ass_esc}'[vout]"
    )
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
        "loudnorm=I=-14:TP=-1.5:LRA=11",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "22",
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
    print(f"[SHORT] Slicing {episode_dir.name} ({start_s:.1f}s -> {start_s + dur_s:.1f}s, {dur_s:.1f}s)...", flush=True)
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
