"""Assemble a 1080p30 MP4: oversampled anti-jitter Ken Burns (2688x1536 -> 1920x1080), smooth chunked xfade crossfades, lossless PCM WAV mixing (compressed to AAC once!), System UI/SFX/BGM, spoken cold open, breathing vignette & OPTIONAL burned-in captions (OFF by default)."""
import argparse
import json
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

CHUNK_SIZE = 14
SAMPLE_RATE = 44100


def load_font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arialbd.ttf" if bold else "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            return ImageFont.truetype(c, size)
    return ImageFont.load_default()


def run_cmd(cmd: list[str], label: str = "") -> None:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        raise RuntimeError(f"FFmpeg failed ({label}):\n{res.stderr[-1400:]}")


def create_placeholder_image(scene: dict, out_path: Path, width: int, height: int) -> None:
    img = Image.new("RGB", (width, height), (8, 12, 22))
    draw = ImageDraw.Draw(img)
    accent = (0, 229, 255) if scene.get("type") == "hero_i2v" else (90, 130, 190)
    draw.rectangle([(60, 60), (width - 60, height - 60)], outline=accent, width=3)
    f_badge = load_font(38, bold=True)
    draw.text((100, 100), f"SHOT {int(scene['id']):02d}", fill=accent, font=f_badge)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG")


def create_system_ui_overlay(text: str, out_path: Path, width: int, height: int) -> None:
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()][:3]
    # Compact top-edge HUD banner so characters' eyes and faces stay unobstructed
    box_w = 720
    box_h = 46 + len(lines) * 38
    x0 = (width - box_w) // 2
    y0 = 26
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.rounded_rectangle([(x0, y0), (x0 + box_w, y0 + box_h)], radius=14, outline=(0, 229, 255, 200), width=8)
    glow = glow.filter(ImageFilter.GaussianBlur(10))
    canvas = Image.alpha_composite(canvas, glow)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([(x0, y0), (x0 + box_w, y0 + box_h)], radius=14, fill=(6, 20, 38, 208), outline=(0, 229, 255, 245), width=3)
    draw.line([(x0 + 22, y0 + 14), (x0 + 160, y0 + 14)], fill=(0, 229, 255, 240), width=2)
    f_head = load_font(28, bold=True)
    f_sub = load_font(22, bold=True)
    ty = y0 + 26
    for idx, ln in enumerate(lines):
        font = f_head if idx == 0 else f_sub
        color = (0, 240, 255, 255) if idx == 0 else (255, 245, 200, 255)
        bbox = draw.textbbox((0, 0), ln, font=font)
        draw.text(((width - (bbox[2] - bbox[0])) // 2, ty), ln, fill=color, font=font)
        ty += 38 if idx == 0 else 34
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "PNG")


IMPACT_WORDS = ["SHOCK!", "BOOM!", "TWIST!", "POWER!"]
QUIET_MOODS = {"sad", "emotional", "melancholy", "calm", "romantic", "sorrow"}
MAX_CALLOUTS_PER_EPISODE = 3


def create_comic_callout_overlay(word: str, out_path: Path, width: int, height: int) -> None:
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    f = load_font(86, bold=True)
    badge = Image.new("RGBA", (540, 180), (0, 0, 0, 0))
    bd = ImageDraw.Draw(badge)
    bd.polygon([(20, 35), (520, 15), (495, 145), (10, 165)], fill=(224, 28, 38, 235), outline=(255, 200, 61, 255), width=8)
    bb = bd.textbbox((0, 0), word, font=f, stroke_width=6)
    tx = (540 - (bb[2] - bb[0])) // 2
    ty = (180 - (bb[3] - bb[1])) // 2 - 6
    bd.text((tx + 4, ty + 5), word, font=f, fill=(0, 0, 0, 230), stroke_width=6, stroke_fill=(0, 0, 0, 230))
    bd.text((tx, ty), word, font=f, fill=(255, 255, 255, 255), stroke_width=6, stroke_fill=(15, 15, 20, 255))
    badge = badge.rotate(8, expand=True, resample=Image.Resampling.BICUBIC)
    canvas.alpha_composite(badge, (width - badge.width - 65, 70))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, "PNG")


def pick_mood_bgm(bgm_dir: Path, mood: str | None) -> Path | None:
    m = (mood or "tension").strip().lower()
    cand = bgm_dir / f"mood_{m}.wav"
    if cand.exists():
        return cand
    fallback = sorted(bgm_dir.glob("*.wav")) + sorted(bgm_dir.glob("*.mp3"))
    return fallback[0] if fallback else None


def render_scene_video_and_wav(
    scene: dict,
    visual_path: Path,
    audio_path: Path,
    out_mp4: Path,
    out_wav: Path,
    video_dur: float,
    audio_span: float,
    width: int,
    height: int,
    fps: int,
    sfx_path: Path | None,
    sfx_volume: float,
    bgm_path: Path | None,
    bgm_volume: float,
    ui_png: Path | None,
    is_video: bool,
    callout_png: Path | None,
) -> None:
    """Render jitter-free oversampled video clip (no audio compression!) AND lossless PCM WAV mix for this scene."""
    frames = max(int(round(video_dur * fps)), fps)
    motion = str(scene.get("motion") or "zoom_in").strip().lower()
    up_w, up_h = 2688, 1536

    # --- 1) Video-only clip (oversampled 2688x1536 -> 1920x1080 prevents zoompan jitter) ---
    v_inputs = ["-stream_loop", "-1", "-i", str(visual_path)] if is_video else ["-i", str(visual_path)]
    ui_idx = callout_idx = None
    next_idx = 1
    if ui_png is not None:
        v_inputs += ["-loop", "1", "-t", f"{video_dur:.3f}", "-i", str(ui_png)]
        ui_idx = next_idx
        next_idx += 1
    if callout_png is not None:
        v_inputs += ["-loop", "1", "-t", f"{video_dur:.3f}", "-i", str(callout_png)]
        callout_idx = next_idx
        next_idx += 1

    if is_video:
        vchain = f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},setsar=1,format=yuv420p[vbase]"
    else:
        y_top = "(ih-ih/zoom)*0.16"
        if motion == "zoom_out":
            zp = f"zoompan=z='max(1.10-0.10*on/{frames},1.0)':x='iw/2-(iw/zoom/2)':y='{y_top}':d={frames}:s={width}x{height}:fps={fps}"
        elif motion == "zoom_in_fast":
            zp = f"zoompan=z='min(1.0+0.12*on/{frames},1.12)':x='iw/2-(iw/zoom/2)':y='{y_top}':d={frames}:s={width}x{height}:fps={fps}"
        elif motion == "pan_right":
            zp = f"zoompan=z=1.10:x='(iw-iw/zoom)*on/{frames}':y='{y_top}':d={frames}:s={width}x{height}:fps={fps}"
        elif motion == "pan_left":
            zp = f"zoompan=z=1.10:x='(iw-iw/zoom)*(1-on/{frames})':y='{y_top}':d={frames}:s={width}x{height}:fps={fps}"
        elif motion == "shake_zoom":
            zp = f"zoompan=z='min(1.0+0.11*on/{frames},1.11)':x='iw/2-(iw/zoom/2)+if(lt(on,8),sin(on*2.3)*6,0)':y='{y_top}+if(lt(on,8),cos(on*3.1)*4,0)':d={frames}:s={width}x{height}:fps={fps}"
        else:
            zp = f"zoompan=z='min(1.0+0.09*on/{frames},1.09)':x='iw/2-(iw/zoom/2)':y='{y_top}':d={frames}:s={width}x{height}:fps={fps}"
        vchain = (
            f"[0:v]scale={up_w}:{up_h}:force_original_aspect_ratio=increase:flags=lanczos,crop={up_w}:{up_h}:(iw-{up_w})/2:(ih-{up_h})*0.18,"
            f"unsharp=5:5:0.35:3:3:0.0,"
            f"{zp},setsar=1,eq=contrast=1.06:saturation=1.10,fps={fps},format=yuv420p[vbase]"
        )

    v_filters = [vchain]
    vout = "vbase"
    if ui_idx is not None:
        v_filters.append(f"[{vout}][{ui_idx}:v]overlay=0:0:enable='between(t,0.18,{video_dur:.3f})'[vui]")
        vout = "vui"
    if callout_idx is not None:
        v_filters.append(f"[{vout}][{callout_idx}:v]overlay=0:0:enable='between(t,0.05,0.70)'[vcop]")
        vout = "vcop"

    v_cmd = [
        "ffmpeg", "-y", *v_inputs,
        "-filter_complex", ";".join(v_filters),
        "-map", f"[{vout}]",
        "-frames:v", str(frames),
        "-an",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "17",
        "-r", str(fps), "-pix_fmt", "yuv420p",
        str(out_mp4),
    ]
    run_cmd(v_cmd, label=f"v_scene_{int(scene['id']):02d}")

    # --- 2) Lossless PCM WAV audio mix (voice + SFX + mood BGM) — zero intermediate AAC/MP3! ---
    a_inputs = ["-i", str(audio_path)]
    mix_labels = ["[avoice]"]
    vo_fade_out = max(0.0, audio_span - 0.025)
    a_filters = [
        f"[0:a]aresample={SAMPLE_RATE},apad=whole_dur={audio_span:.4f},atrim=0:{audio_span:.4f},"
        "highpass=f=75,lowpass=f=14500,"
        "equalizer=f=220:t=q:w=1.0:g=1.8,"
        "equalizer=f=3200:t=q:w=1.5:g=-1.2,"
        "acompressor=threshold=-20dB:ratio=2.2:attack=15:release=180,"
        f"afade=t=in:st=0:d=0.015,afade=t=out:st={vo_fade_out:.4f}:d=0.025,volume=1.0[avoice]"
    ]
    a_idx = 1
    if sfx_path is not None and sfx_path.exists():
        a_inputs += ["-i", str(sfx_path)]
        a_filters.append(f"[{a_idx}:a]aresample={SAMPLE_RATE},volume={sfx_volume:.2f}[asfx]")
        mix_labels.append("[asfx]")
        a_idx += 1
    if bgm_path is not None and bgm_path.exists():
        a_inputs += ["-stream_loop", "-1", "-t", f"{audio_span:.4f}", "-i", str(bgm_path)]
        a_filters.append(f"[{a_idx}:a]aresample={SAMPLE_RATE},lowpass=f=1100,volume={bgm_volume:.3f}[abgm]")
        mix_labels.append("[abgm]")
        a_idx += 1

    if len(mix_labels) == 1:
        a_filters.append("[avoice]anull[aout]")
    else:
        a_filters.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0[aout]")

    a_cmd = [
        "ffmpeg", "-y", *a_inputs,
        "-filter_complex", ";".join(a_filters),
        "-map", "[aout]",
        "-t", f"{audio_span:.4f}",
        "-ac", "2", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
        str(out_wav),
    ]
    run_cmd(a_cmd, label=f"a_scene_{int(scene['id']):02d}")


def xfade_group(items: list[dict], fade_dur: float, out_mp4: Path, fps: int) -> None:
    """Chain clips with smooth cross-dissolves (fadewhite after cold open, fadeblack on mood change)."""
    if len(items) == 1:
        run_cmd(["ffmpeg", "-y", "-i", str(items[0]["path"]), "-c", "copy", str(out_mp4)], label=f"copy_{out_mp4.stem}")
        return
    inputs = []
    fc_parts = []
    for i, it in enumerate(items):
        inputs += ["-i", str(it["path"])]
        fc_parts.append(f"[{i}:v]settb=AVTB,fps={fps},format=yuv420p[v{i}]")
    prev = "[v0]"
    cum_offset = 0.0
    for i in range(1, len(items)):
        cum_offset += items[i - 1]["span"]
        nxt = f"[v{i}]"
        lbl = "[vout]" if i == len(items) - 1 else f"[vx{i}]"
        if items[i - 1].get("is_cold_open"):
            trans = "fadewhite"
        elif items[i - 1]["last_mood"] != items[i]["first_mood"]:
            trans = "fadeblack"
        else:
            trans = "fade"
        fc_parts.append(f"{prev}{nxt}xfade=transition={trans}:duration={fade_dur:.3f}:offset={cum_offset:.3f}{lbl}")
        prev = lbl
    cmd = [
        "ffmpeg", "-y", *inputs,
        "-filter_complex", ";".join(fc_parts),
        "-map", "[vout]",
        "-an",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "17",
        "-r", str(fps), "-pix_fmt", "yuv420p",
        str(out_mp4),
    ]
    run_cmd(cmd, label=out_mp4.stem)
    # Reclaim intermediate clip disk immediately (critical for 40-min episodes on 14 GB runners)
    for it in items:
        p = Path(it["path"])
        if p.exists() and p != out_mp4:
            p.unlink(missing_ok=True)


def _shift_ass_file(ass_p: Path, shift_s: float) -> None:
    if shift_s <= 0 or not ass_p.exists():
        return

    def _sh(ts: str) -> str:
        h, m, s = ts.split(":")
        tot = int(h) * 3600 + int(m) * 60 + float(s) + shift_s
        nh, rem = divmod(tot, 3600)
        nm, ns = divmod(rem, 60)
        return f"{int(nh)}:{int(nm):02d}:{ns:05.2f}"

    out_l = []
    for ln in ass_p.read_text(encoding="utf-8").splitlines():
        if ln.startswith("Dialogue:"):
            parts = ln.split(",", 9)
            if len(parts) >= 10:
                parts[1], parts[2] = _sh(parts[1]), _sh(parts[2])
                ln = ",".join(parts)
        out_l.append(ln)
    ass_p.write_text("\n".join(out_l) + "\n", encoding="utf-8")


def _shift_srt_file(srt_p: Path, shift_s: float) -> None:
    if shift_s <= 0 or not srt_p.exists():
        return

    def _sh(ts: str) -> str:
        hms, ms = ts.split(",")
        h, m, s = [int(x) for x in hms.split(":")]
        tot_ms = (h * 3600 + m * 60 + s) * 1000 + int(ms) + int(round(shift_s * 1000))
        nh, rem = divmod(tot_ms, 3600000)
        nm, rem = divmod(rem, 60000)
        ns, nms = divmod(rem, 1000)
        return f"{nh:02d}:{nm:02d}:{ns:02d},{nms:03d}"

    raw = srt_p.read_text(encoding="utf-8")
    shifted = re.sub(
        r"(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})",
        lambda m: f"{_sh(m.group(1))} --> {_sh(m.group(2))}",
        raw,
    )
    srt_p.write_text(shifted, encoding="utf-8")


def assemble(episode_dir: Path, fade_dur: float = 0.6, burn_captions: bool | None = None) -> Path:
    root = episode_dir.parent.parent
    data = json.loads((episode_dir / "episode.json").read_text(encoding="utf-8"))
    width, height, fps = int(data.get("width", 1920)), int(data.get("height", 1080)), int(data.get("fps", 30))
    bgm_volume, sfx_volume = float(data.get("bgm_volume", 0.09)), float(data.get("sfx_volume", 0.65))
    if burn_captions is None:
        burn_captions = os.environ.get("ENABLE_BURNED_CAPTIONS", "false").strip().lower() in ("1", "true", "yes", "on")

    images_dir, clips_dir, audio_dir = episode_dir / "images", episode_dir / "clips", episode_dir / "audio"
    out_dir = episode_dir / "output"
    temp_dir = out_dir / "_tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    sfx_dir = root / "assets" / "sfx"
    bgm_dir = root / "assets" / "bgm"

    scenes_list = data.get("scenes", [])
    if not scenes_list:
        raise RuntimeError("Episode has 0 scenes.")

    raw_spans = [float(sc["duration"]) for sc in scenes_list]
    safe_fade = 0.0 if len(scenes_list) == 1 else round(min(fade_dur, max(0.20, min(raw_spans) * 0.30)) * fps) / fps
    fade_frames = int(round(safe_fade * fps))
    span_frames = [max(fade_frames + 1, int(round(s * fps))) for s in raw_spans]
    spans = [sf / float(fps) for sf in span_frames]

    burn_captions_flag = burn_captions
    callouts_enabled = os.environ.get("ENABLE_CALLOUTS", "false").strip().lower() in ("1", "true", "yes", "on")
    cold_open_enabled = os.environ.get("ENABLE_COLD_OPEN", "false").strip().lower() in ("1", "true", "yes", "on")
    jobs = []
    video_items: list[dict] = []
    audio_parts: list[Path] = []
    callouts_used = 0
    for idx, sc in enumerate(scenes_list):
        sid = int(sc["id"])
        audio_path = audio_dir / sc["audio_file"]
        mp4_override = clips_dir / f"shot_{sid:02d}.mp4"
        img_path = images_dir / f"shot_{sid:02d}.png"
        if not img_path.exists():
            jpg_alt = images_dir / f"shot_{sid:02d}.jpg"
            img_path = jpg_alt if jpg_alt.exists() else (temp_dir / f"placeholder_{sid:02d}.png")
        is_video = mp4_override.exists()
        visual_path = mp4_override if is_video else img_path
        if not is_video and "placeholder_" in visual_path.name:
            create_placeholder_image(sc, visual_path, width, height)
        ui_png = None
        if sc.get("system_ui"):
            ui_png = temp_dir / f"ui_{sid:02d}.png"
            create_system_ui_overlay(sc["system_ui"], ui_png, width, height)
        sfx_path = (sfx_dir / f"{sc['sfx']}.wav") if sc.get("sfx") else None
        bgm_path = pick_mood_bgm(bgm_dir, sc.get("mood"))
        cur_mood = (sc.get("mood") or "tension").strip().lower()
        callout_png = None
        if callouts_enabled and sc.get("motion") == "shake_zoom" and cur_mood not in QUIET_MOODS and callouts_used < MAX_CALLOUTS_PER_EPISODE:
            callout_png = temp_dir / f"callout_{sid:02d}.png"
            create_comic_callout_overlay(IMPACT_WORDS[callouts_used % len(IMPACT_WORDS)], callout_png, width, height)
            callouts_used += 1

        part_mp4 = temp_dir / f"vpart_{sid:02d}.mp4"
        part_wav = temp_dir / f"apart_{sid:02d}.wav"
        video_dur = (span_frames[idx] + (fade_frames if idx < len(scenes_list) - 1 else 0)) / float(fps)
        video_items.append({
            "path": part_mp4,
            "span": spans[idx],
            "first_mood": cur_mood,
            "last_mood": cur_mood,
            "is_cold_open": False,
        })
        audio_parts.append(part_wav)
        jobs.append((sc, visual_path, audio_path, part_mp4, part_wav, video_dur, spans[idx], width, height, fps, sfx_path, sfx_volume, bgm_path, bgm_volume, ui_png, is_video, callout_png))

    workers = max(2, min(4, os.cpu_count() or 2))
    print(f"[ASM] Rendering {len(jobs)} oversampled clips (2688x1536 -> {width}x{height}, fade={safe_fade}s, burn_cc={burn_captions_flag}, cold_open={cold_open_enabled}, callouts={callouts_used}, workers={workers})...", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(render_scene_video_and_wav, *j): int(j[0]["id"]) for j in jobs}
        done = 0
        for fut in as_completed(futs):
            fut.result()
            done += 1
            if done == 1 or done % 10 == 0 or done == len(jobs):
                print(f"[ASM] Progress: {done}/{len(jobs)} shots done", flush=True)

    # Optional climax cold open (disabled by default to avoid spoiling the payoff or burning red banners)
    cold_open_sec = 0.0
    if cold_open_enabled and len(scenes_list) >= 6:
        half = len(scenes_list) // 2
        best_sc = max(
            scenes_list[half:],
            key=lambda s: (4 if s.get("type") == "hero_i2v" else 0) + (3 if s.get("system_ui") else 0) + (2 if s.get("motion") == "shake_zoom" else 0) + (1 if s.get("sfx") else 0),
        )
        b_sid = int(best_sc["id"])
        b_img = images_dir / f"shot_{b_sid:02d}.png"
        if not b_img.exists():
            b_img = images_dir / f"shot_{b_sid:02d}.jpg"
        b_audio = audio_dir / str(best_sc.get("audio_file") or f"scene_{b_sid:02d}.wav")
        if b_img.exists():
            cold_open_sec = 4.5
            co_frames = int(round(cold_open_sec * fps))
            co_video_frames = co_frames + fade_frames
            co_video_dur = co_video_frames / float(fps)

            teaser_png = temp_dir / "cold_open_badge.png"
            t_img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            td = ImageDraw.Draw(t_img)
            t_lbl = "WAIT FOR THE END..." if episode_dir.name.endswith("_en") else "END TAK DEKHO..."
            tf = load_font(54, bold=True)
            tb = td.textbbox((0, 0), t_lbl, font=tf)
            tw, th = (tb[2] - tb[0]) + 64, (tb[3] - tb[1]) + 28
            tx0, ty0 = (width - tw) // 2, 95
            td.rounded_rectangle([(tx0, ty0), (tx0 + tw, ty0 + th)], radius=18, fill=(224, 28, 38, 232), outline=(255, 200, 61, 255), width=5)
            td.text(((width - (tb[2] - tb[0])) // 2, ty0 + 10), t_lbl, font=tf, fill=(255, 255, 255, 255), stroke_width=3, stroke_fill=(10, 10, 14, 255))
            t_img.save(teaser_png, "PNG")

            cold_mp4 = temp_dir / "v_cold_open.mp4"
            cold_wav = temp_dir / "a_cold_open.wav"
            t_sfx = sfx_dir / "bass_drop.wav"
            try:
                co_vf = (
                    f"[0:v]scale=2688:1536:force_original_aspect_ratio=increase:flags=lanczos,crop=2688:1536,"
                    f"unsharp=5:5:0.35:3:3:0.0,"
                    f"zoompan=z='min(1.0+0.16*on/{co_video_frames},1.16)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={co_video_frames}:s={width}x{height}:fps={fps},"
                    f"setsar=1,eq=contrast=1.08:saturation=1.12,fps={fps},format=yuv420p[vb];"
                    f"[vb][1:v]overlay=0:0[vout]"
                )
                run_cmd(
                    [
                        "ffmpeg", "-y",
                        "-i", str(b_img),
                        "-loop", "1", "-t", f"{co_video_dur:.3f}", "-i", str(teaser_png),
                        "-filter_complex", co_vf,
                        "-map", "[vout]",
                        "-frames:v", str(co_video_frames),
                        "-an",
                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "17",
                        "-r", str(fps), "-pix_fmt", "yuv420p",
                        str(cold_mp4),
                    ],
                    label="v_cold_open",
                )

                co_inputs = []
                if b_audio.exists() and t_sfx.exists():
                    co_inputs += ["-i", str(b_audio), "-i", str(t_sfx)]
                    co_af = (
                        f"[0:a]aresample={SAMPLE_RATE},atrim=0:{cold_open_sec:.3f},afade=t=out:st={cold_open_sec-0.45:.3f}:d=0.45,volume=1.05,apad=whole_dur={cold_open_sec:.3f}[av];"
                        f"[1:a]aresample={SAMPLE_RATE},volume=0.45,apad=whole_dur={cold_open_sec:.3f}[as];"
                        f"[av][as]amix=inputs=2:duration=first:normalize=0[aout]"
                    )
                elif b_audio.exists():
                    co_inputs += ["-i", str(b_audio)]
                    co_af = f"[0:a]aresample={SAMPLE_RATE},atrim=0:{cold_open_sec:.3f},afade=t=out:st={cold_open_sec-0.45:.3f}:d=0.45,volume=1.05,apad=whole_dur={cold_open_sec:.3f}[aout]"
                elif t_sfx.exists():
                    co_inputs += ["-i", str(t_sfx)]
                    co_af = f"[0:a]aresample={SAMPLE_RATE},volume=0.80,apad=whole_dur={cold_open_sec:.3f}[aout]"
                else:
                    co_inputs += ["-f", "lavfi", "-t", f"{cold_open_sec:.3f}", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=stereo"]
                    co_af = "[0:a]anull[aout]"
                run_cmd(
                    [
                        "ffmpeg", "-y", *co_inputs,
                        "-filter_complex", co_af,
                        "-map", "[aout]",
                        "-t", f"{cold_open_sec:.3f}",
                        "-ac", "2", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
                        str(cold_wav),
                    ],
                    label="a_cold_open",
                )
                video_items.insert(0, {"path": cold_mp4, "span": cold_open_sec, "first_mood": "cold_open", "last_mood": "cold_open", "is_cold_open": True})
                audio_parts.insert(0, cold_wav)
                print(f"[ASM] Prepended 4.5s spoken climax cold open (shot_{b_sid:02d}).", flush=True)
            except Exception as ce:
                print(f"[ASM] Cold open skipped ({ce}).", flush=True)
                cold_open_sec = 0.0

    if cold_open_sec > 0:
        prev_co = float(data.get("cold_open_sec", 0.0))
        if abs(prev_co - cold_open_sec) > 0.05:
            _shift_ass_file(audio_dir / "captions.ass", cold_open_sec)
            _shift_srt_file(audio_dir / "captions.srt", cold_open_sec)
        data["cold_open_sec"] = cold_open_sec
        (episode_dir / "episode.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    elif float(data.get("cold_open_sec", 0.0)) > 0.0:
        data["cold_open_sec"] = 0.0
        (episode_dir / "episode.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    total_video_dur = sum(it["span"] for it in video_items)

    # Smooth chunked xfade video merge (fade within same mood, fadeblack on mood change, fadewhite out of cold open)
    pass_idx = 0
    while len(video_items) > 1:
        next_items = []
        for g_idx, start_i in enumerate(range(0, len(video_items), CHUNK_SIZE)):
            batch = video_items[start_i : start_i + CHUNK_SIZE]
            g_mp4 = temp_dir / f"xf_p{pass_idx}_g{g_idx:02d}.mp4"
            xfade_group(batch, safe_fade, g_mp4, fps)
            next_items.append({
                "path": g_mp4,
                "span": sum(b["span"] for b in batch),
                "first_mood": batch[0]["first_mood"],
                "last_mood": batch[-1]["last_mood"],
                "is_cold_open": False,
            })
        video_items = next_items
        print(f"[ASM] Crossfade pass {pass_idx}: merged into {len(video_items)} chunk(s).", flush=True)
        pass_idx += 1

    merged_video = video_items[0]["path"]

    # Lossless WAV concat -> ONE single-stage loudnorm master pass -> ONE final AAC 192k encode!
    a_concat = temp_dir / "audio_concat.txt"
    a_concat.write_text("\n".join(f"file '{p.as_posix()}'" for p in audio_parts) + "\n", encoding="utf-8")
    raw_master_wav = temp_dir / "master_raw.wav"
    master_wav = audio_dir / "master_audio.wav"
    run_cmd(["ffmpeg", "-y", "-fflags", "+genpts", "-f", "concat", "-safe", "0", "-i", str(a_concat), "-c", "copy", str(raw_master_wav)], label="audio_concat")
    run_cmd(
        [
            "ffmpeg", "-y", "-i", str(raw_master_wav),
            "-af", "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=44100",
            "-ac", "2", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
            str(master_wav),
        ],
        label="master_loudnorm",
    )
    raw_master_wav.unlink(missing_ok=True)
    a_concat.unlink(missing_ok=True)
    for ap in audio_parts:
        ap.unlink(missing_ok=True)

    final_mp4 = out_dir / f"final_{episode_dir.name}.mp4"
    fade_out_st = max(0.0, total_video_dur - 1.2)
    vf = f"vignette=angle=PI/5.2,fade=t=in:st=0:d=0.55,fade=t=out:st={fade_out_st:.2f}:d=1.2"
    if burn_captions_flag and (audio_dir / "captions.ass").exists():
        ass_escaped = (audio_dir / "captions.ass").as_posix().replace(":", r"\:")
        vf += f",ass='{ass_escaped}'"
    af_final = f"afade=t=in:st=0:d=0.25,afade=t=out:st={fade_out_st:.2f}:d=1.2"

    print(f"[ASM] Final single-pass encode (burn_captions={burn_captions_flag}, -14 LUFS single-stage AAC, CRF 19)...", flush=True)
    run_cmd(
        [
            "ffmpeg", "-y", "-fflags", "+genpts",
            "-i", str(merged_video),
            "-i", str(master_wav),
            "-vf", vf,
            "-af", af_final,
            "-map", "0:v", "-map", "1:a",
            "-c:v", "libx264", "-preset", "fast", "-crf", "19", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE), "-ac", "2",
            "-movflags", "+faststart",
            "-shortest",
            str(final_mp4),
        ],
        label="final_mix",
    )
    print(f"[ASM] Done! {final_mp4} ({final_mp4.stat().st_size // (1024 * 1024)} MB)", flush=True)
    return final_mp4


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    parser.add_argument("--fade", type=float, default=0.6)
    parser.add_argument("--burn-captions", action="store_true", help="Burn ASS captions onto video (default: off; use soft CC)")
    args = parser.parse_args()
    burn = True if args.burn_captions else None
    assemble(Path(__file__).resolve().parent.parent / "episodes" / args.episode, fade_dur=args.fade, burn_captions=burn)


if __name__ == "__main__":
    main()
