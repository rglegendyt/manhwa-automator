"""Assemble a 1080p MP4 manhwa episode (Ken Burns, System UI, SFX, mood BGM, spoken cold open, breathing vignette & ASS captions)."""
import argparse
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont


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
        raise RuntimeError(f"FFmpeg failed ({label}):\n{res.stderr[-1200:]}")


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
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    box_w = 880
    box_h = 110 + len(lines) * 62
    x0 = (width - box_w) // 2
    y0 = 120
    glow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glow)
    gdraw.rounded_rectangle([(x0, y0), (x0 + box_w, y0 + box_h)], radius=18, outline=(0, 229, 255, 220), width=12)
    glow = glow.filter(ImageFilter.GaussianBlur(14))
    canvas = Image.alpha_composite(canvas, glow)
    draw = ImageDraw.Draw(canvas)
    draw.rounded_rectangle([(x0, y0), (x0 + box_w, y0 + box_h)], radius=18, fill=(6, 20, 38, 220), outline=(0, 229, 255, 255), width=4)
    draw.line([(x0 + 28, y0 + 22), (x0 + 220, y0 + 22)], fill=(0, 229, 255, 255), width=3)
    f_head = load_font(42, bold=True)
    f_sub = load_font(34, bold=True)
    ty = y0 + 48
    for idx, ln in enumerate(lines):
        font = f_head if idx == 0 else f_sub
        color = (0, 240, 255, 255) if idx == 0 else (255, 245, 200, 255)
        bbox = draw.textbbox((0, 0), ln, font=font)
        draw.text(((width - (bbox[2] - bbox[0])) // 2, ty), ln, fill=color, font=font)
        ty += 62 if idx == 0 else 54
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


def render_scene_clip(scene, visual_path, audio_path, out_mp4, width, height, fps, sfx_path, sfx_volume, bgm_path, bgm_volume, ui_png, is_video, transition_in=False, callout_png=None):
    dur = float(scene["duration"])
    frames = max(int(round(dur * fps)), fps)
    motion = scene.get("motion", "zoom_in")
    inputs = ["-stream_loop", "-1", "-i", str(visual_path)] if is_video else ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(visual_path)]
    inputs += ["-i", str(audio_path)]
    ui_idx = sfx_idx = bgm_idx = callout_idx = None
    next_idx = 2
    if ui_png is not None:
        inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(ui_png)]
        ui_idx = next_idx
        next_idx += 1
    if sfx_path is not None and sfx_path.exists():
        inputs += ["-i", str(sfx_path)]
        sfx_idx = next_idx
        next_idx += 1
    if bgm_path is not None and bgm_path.exists():
        inputs += ["-stream_loop", "-1", "-t", f"{dur:.3f}", "-i", str(bgm_path)]
        bgm_idx = next_idx
        next_idx += 1
    if callout_png is not None:
        inputs += ["-loop", "1", "-t", f"{dur:.3f}", "-i", str(callout_png)]
        callout_idx = next_idx
        next_idx += 1
    if is_video:
        vchain = f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},fps={fps},format=yuv420p[vbase]"
    else:
        if motion == "zoom_out":
            zp = f"zoompan=z='max(1.12-0.12*on/{frames},1.0)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
        elif motion == "pan_right":
            zp = f"zoompan=z=1.10:x='(iw-iw/zoom)*on/{frames}':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
        elif motion == "pan_left":
            zp = f"zoompan=z=1.10:x='(iw-iw/zoom)*(1-on/{frames})':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
        elif motion == "shake_zoom":
            zp = f"zoompan=z='min(1.0+0.14*on/{frames},1.14)':x='iw/2-(iw/zoom/2)+if(lt(on,12),sin(on*2.3)*14,0)':y='ih/2-(ih/zoom/2)+if(lt(on,12),cos(on*3.1)*8,0)':d={frames}:s={width}x{height}:fps={fps}"
        else:
            zp = f"zoompan=z='min(1.0+0.10*on/{frames},1.10)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={frames}:s={width}x{height}:fps={fps}"
        vchain = f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},{zp},format=yuv420p[vbase]"
    filters = [vchain]
    vout = "vbase"
    if transition_in and dur > 0.6:
        filters.append(f"[{vout}]fade=t=in:st=0:d=0.22:color=black[vtr]")
        vout = "vtr"
    if ui_idx is not None:
        filters.append(f"[{vout}][{ui_idx}:v]overlay=0:0:enable='between(t,0.18,{dur:.3f})'[vui]")
        vout = "vui"
    if callout_idx is not None:
        filters.append(f"[{vout}][{callout_idx}:v]overlay=0:0:enable='between(t,0.05,0.70)'[vcop]")
        vout = "vcop"

    mix_labels = ["[avoice]"]
    filters.append(f"[1:a]apad=whole_dur={dur:.3f},volume=1.0[avoice]")
    if sfx_idx is not None:
        filters.append(f"[{sfx_idx}:a]volume={sfx_volume:.2f}[asfx]")
        mix_labels.append("[asfx]")
    if bgm_idx is not None:
        filters.append(f"[{bgm_idx}:a]volume={bgm_volume:.3f}[abgm]")
        mix_labels.append("[abgm]")
    if len(mix_labels) == 1:
        filters.append("[avoice]anull[aout]")
    else:
        filters.append(f"{''.join(mix_labels)}amix=inputs={len(mix_labels)}:duration=first:normalize=0[aout]")

    cmd = ["ffmpeg", "-y", *inputs, "-filter_complex", ";".join(filters), "-map", f"[{vout}]", "-map", "[aout]", "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", str(out_mp4)]
    run_cmd(cmd, label=f"scene_{int(scene['id']):02d}")


def assemble(episode_dir: Path) -> Path:
    root = episode_dir.parent.parent
    data = json.loads((episode_dir / "episode.json").read_text(encoding="utf-8"))
    width, height, fps = int(data.get("width", 1920)), int(data.get("height", 1080)), int(data.get("fps", 30))
    bgm_volume, sfx_volume = float(data.get("bgm_volume", 0.09)), float(data.get("sfx_volume", 0.65))
    images_dir, clips_dir, audio_dir = episode_dir / "images", episode_dir / "clips", episode_dir / "audio"
    out_dir = episode_dir / "output"
    temp_dir = out_dir / "_tmp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    sfx_dir = root / "assets" / "sfx"
    bgm_dir = root / "assets" / "bgm"
    jobs = []
    part_files = []
    prev_mood = None
    callouts_used = 0
    for sc in data["scenes"]:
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
        part_mp4 = temp_dir / f"part_{sid:02d}.mp4"
        part_files.append(part_mp4)
        cur_mood = (sc.get("mood") or "tension").strip().lower()
        trans_in = prev_mood is not None and cur_mood != prev_mood
        prev_mood = cur_mood
        # Cap comic impact callouts to MAX_CALLOUTS_PER_EPISODE and skip quiet/emotional scenes
        callout_png = None
        if sc.get("motion") == "shake_zoom" and cur_mood not in QUIET_MOODS and callouts_used < MAX_CALLOUTS_PER_EPISODE:
            callout_png = temp_dir / f"callout_{sid:02d}.png"
            create_comic_callout_overlay(IMPACT_WORDS[callouts_used % len(IMPACT_WORDS)], callout_png, width, height)
            callouts_used += 1
        jobs.append((sc, visual_path, audio_path, part_mp4, width, height, fps, sfx_path, sfx_volume, bgm_path, bgm_volume, ui_png, is_video, trans_in, callout_png))
    print(f"[ASM] Rendering {len(jobs)} scene clips in parallel (max_workers=2, callouts={callouts_used})...", flush=True)
    with ThreadPoolExecutor(max_workers=2) as ex:
        futs = {ex.submit(render_scene_clip, *j): int(j[0]["id"]) for j in jobs}
        done = 0
        for fut in as_completed(futs):
            fut.result()
            done += 1
            if done == 1 or done % 5 == 0 or done == len(jobs):
                print(f"[ASM] Progress: {done}/{len(jobs)} shots done", flush=True)

    # Spoken climax cold open (~4.5s teaser using climax scene's actual narration + subtle bass drop)
    cold_open_sec = 0.0
    scenes_list = data.get("scenes", [])
    if len(scenes_list) >= 6:
        half = len(scenes_list) // 2
        best_sc = max(
            scenes_list[half:],
            key=lambda s: (4 if s.get("type") == "hero_i2v" else 0) + (3 if s.get("system_ui") else 0) + (2 if s.get("motion") == "shake_zoom" else 0) + (1 if s.get("sfx") else 0),
        )
        b_sid = int(best_sc["id"])
        b_img = images_dir / f"shot_{b_sid:02d}.png"
        if not b_img.exists():
            b_img = images_dir / f"shot_{b_sid:02d}.jpg"
        b_audio = audio_dir / str(best_sc.get("audio_file") or f"scene_{b_sid:02d}.mp3")
        if b_img.exists():
            cold_open_sec = 4.5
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

            cold_mp4 = temp_dir / "cold_open.mp4"
            t_sfx = sfx_dir / "bass_drop.wav"
            t_frames = int(round(cold_open_sec * fps))
            t_inputs = ["-loop", "1", "-t", f"{cold_open_sec:.2f}", "-i", str(b_img), "-loop", "1", "-t", f"{cold_open_sec:.2f}", "-i", str(teaser_png)]
            if b_audio.exists() and t_sfx.exists():
                t_inputs += ["-i", str(b_audio), "-i", str(t_sfx)]
                t_af = (
                    f"[2:a]atrim=0:{cold_open_sec:.2f},afade=t=out:st={cold_open_sec-0.45:.2f}:d=0.45,volume=1.05,aresample=44100[av];"
                    f"[3:a]volume=0.45,apad=whole_dur={cold_open_sec:.2f},aresample=44100[as];"
                    f"[av][as]amix=inputs=2:duration=first:normalize=0[aout]"
                )
            elif b_audio.exists():
                t_inputs += ["-i", str(b_audio)]
                t_af = f"[2:a]atrim=0:{cold_open_sec:.2f},afade=t=out:st={cold_open_sec-0.45:.2f}:d=0.45,volume=1.05,apad=whole_dur={cold_open_sec:.2f},aresample=44100[aout]"
            elif t_sfx.exists():
                t_inputs += ["-i", str(t_sfx)]
                t_af = f"[2:a]volume=0.80,apad=whole_dur={cold_open_sec:.2f},aresample=44100[aout]"
            else:
                t_inputs += ["-f", "lavfi", "-t", f"{cold_open_sec:.2f}", "-i", "anullsrc=r=44100:cl=stereo"]
                t_af = "[2:a]anull[aout]"
            t_vf = (
                f"[0:v]scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height},"
                f"zoompan=z='min(1.0+0.18*on/{t_frames},1.18)':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d={t_frames}:s={width}x{height}:fps={fps},"
                f"eq=contrast=1.12:saturation=1.18,format=yuv420p[vb];"
                f"[vb][1:v]overlay=0:0,fade=t=out:st={cold_open_sec - 0.30:.2f}:d=0.30:color=white[vout]"
            )
            try:
                run_cmd(["ffmpeg", "-y", *t_inputs, "-filter_complex", f"{t_vf};{t_af}", "-map", "[vout]", "-map", "[aout]", "-t", f"{cold_open_sec:.2f}", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", str(cold_mp4)], label="cold_open")
                part_files.insert(0, cold_mp4)
                print(f"[ASM] Prepended 4.5s spoken climax cold open (shot_{b_sid:02d}).", flush=True)
            except Exception as ce:
                print(f"[ASM] Cold open skipped ({ce}).", flush=True)
                cold_open_sec = 0.0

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
        import re as _re
        raw = srt_p.read_text(encoding="utf-8")
        shifted = _re.sub(r"(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})", lambda m: f"{_sh(m.group(1))} --> {_sh(m.group(2))}", raw)
        srt_p.write_text(shifted, encoding="utf-8")

    if cold_open_sec > 0:
        prev_co = float(data.get("cold_open_sec", 0.0))
        if abs(prev_co - cold_open_sec) > 0.05:
            _shift_ass_file(audio_dir / "captions.ass", cold_open_sec)
            _shift_srt_file(audio_dir / "captions.srt", cold_open_sec)
        data["cold_open_sec"] = cold_open_sec
        (episode_dir / "episode.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

    concat_txt = temp_dir / "concat.txt"
    concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in part_files) + "\n", encoding="utf-8")
    merged_mp4 = temp_dir / "merged_raw.mp4"
    run_cmd(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt), "-c", "copy", str(merged_mp4)], label="concat")
    final_mp4 = out_dir / f"final_{episode_dir.name}.mp4"
    ass_escaped = (audio_dir / "captions.ass").as_posix().replace(":", r"\:")
    # Clean breathing vignette + subtitles without heavy temporal grain (faster H.264 encode & smaller MP4)
    vf = f"vignette=angle=PI/4+0.03*sin(t*0.8),ass='{ass_escaped}'"
    cmd = ["ffmpeg", "-y", "-i", str(merged_mp4), "-vf", vf, "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(final_mp4)]
    print("[ASM] Applying breathing vignette, subtitles & -14 LUFS loudness...", flush=True)
    run_cmd(cmd, label="final_mix")
    print(f"[ASM] Done! {final_mp4}", flush=True)
    return final_mp4


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    args = parser.parse_args()
    assemble(Path(__file__).resolve().parent.parent / "episodes" / args.episode)


if __name__ == "__main__":
    main()
