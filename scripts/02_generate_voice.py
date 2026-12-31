"""Generate per-scene neural voiceover MP3s (Kokoro-82M for EN, Kaggle Indic Parler-TTS for HI) with pause_after pacing & real acoustic chunk-synced ASS/SRT subtitles."""
import argparse
import json
import re
import subprocess
from pathlib import Path

import numpy as np

# Kokoro-82M English cast: (lang_code, voice_id, speed)
KOKORO_EN_CAST = {
    "narrator":  ("a", "am_michael", 1.04),
    "male_lead": ("a", "am_fenrir",  1.06),
    "female":    ("a", "af_heart",   1.02),
    "villain":   ("a", "am_onyx",    0.95),
    "ally":      ("b", "bm_george",  1.03),
}

_KOKORO_PIPELINES: dict[str, object] = {}


def get_episode_lang(data: dict, episode_dir: Path) -> str:
    lang = str(data.get("language") or "").strip().lower()
    if lang in ("hi", "en"):
        return lang
    if str(data.get("voice_engine") or "").strip().lower() == "kokoro-82m":
        return "en"
    if episode_dir.name.endswith("_en"):
        return "en"
    return "hi"


def get_pause_after(scene: dict) -> float:
    try:
        return round(max(0.12, min(0.85, float(scene.get("pause_after", 0.22)))), 3)
    except Exception:
        return 0.22


def _get_kokoro_pipeline(lang_code: str):
    if lang_code not in _KOKORO_PIPELINES:
        from kokoro import KPipeline

        print(f"[VO] Loading Kokoro-82M pipeline (lang_code='{lang_code}')...", flush=True)
        _KOKORO_PIPELINES[lang_code] = KPipeline(lang_code=lang_code, repo_id="hexgrad/Kokoro-82M")
    return _KOKORO_PIPELINES[lang_code]


def synthesize_kokoro_en(text: str, out_mp3: Path, speaker: str) -> tuple[str, list[dict], float]:
    """Synthesize English speech via Kokoro-82M and return (voice_id, chunk_segments, raw_duration_s)."""
    import soundfile as sf

    lang_code, voice_id, speed = KOKORO_EN_CAST.get(speaker, KOKORO_EN_CAST["narrator"])
    pipe = _get_kokoro_pipeline(lang_code)
    clean_text = text.strip()
    if not clean_text:
        raise ValueError("Empty English narration text.")

    gap_s = 0.08
    gap = np.zeros(int(24000 * gap_s), dtype=np.float32)
    chunks: list[np.ndarray] = []
    segments: list[dict] = []
    cursor = 0.0
    for gs, _ps, audio in pipe(clean_text, voice=voice_id, speed=speed, split_pattern=r"(?<=[.!?])\s+"):
        if audio is None:
            continue
        arr = audio.detach().cpu().numpy() if hasattr(audio, "detach") else np.asarray(audio)
        arr = np.asarray(arr, dtype=np.float32).reshape(-1)
        if arr.size == 0 or not np.isfinite(arr).all():
            continue
        if chunks:
            chunks.append(gap)
            cursor += gap_s
        seg_dur = len(arr) / 24000.0
        txt = str(gs or "").strip()
        if txt:
            segments.append({"start": round(cursor, 3), "end": round(cursor + seg_dur, 3), "text": txt})
        chunks.append(arr)
        cursor += seg_dur

    if not chunks:
        raise RuntimeError(f"Kokoro-82M produced empty audio for voice={voice_id}.")

    full = np.concatenate(chunks)
    peak = float(np.max(np.abs(full)))
    if peak < 1e-4:
        raise RuntimeError(f"Kokoro-82M produced silent audio for voice={voice_id}.")
    if peak > 0.98:
        full = full * (0.95 / peak)

    tmp_wav = out_mp3.with_suffix(".kokoro.wav")
    sf.write(str(tmp_wav), full, 24000, subtype="PCM_16")
    try:
        res = subprocess.run(
            ["ffmpeg", "-y", "-i", str(tmp_wav), "-c:a", "libmp3lame", "-q:a", "3", str(out_mp3)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0 or not out_mp3.exists() or out_mp3.stat().st_size < 1000:
            raise RuntimeError(f"FFmpeg MP3 encode failed:\n{res.stderr[-800:]}")
    finally:
        tmp_wav.unlink(missing_ok=True)
    return voice_id, segments, len(full) / 24000.0


def _scale_segments(segments: list[dict], raw_dur: float, target_dur: float) -> list[dict]:
    if not segments or raw_dur <= 0 or target_dur <= 0:
        return segments
    ratio = target_dur / raw_dur
    out = []
    for seg in segments:
        st = max(0.0, min(target_dur, float(seg["start"]) * ratio))
        en = max(st, min(target_dur, float(seg["end"]) * ratio))
        out.append({"start": round(st, 3), "end": round(en, 3), "text": seg["text"]})
    return out


def map_hi_segments(narration: str, timing_entry: dict | None, audio_dur: float) -> list[dict]:
    """Map real Kaggle Indic Parler-TTS chunk durations onto readable Roman Hinglish caption text."""
    if not timing_entry or not isinstance(timing_entry, dict):
        return []
    chunk_durs = [float(x) for x in (timing_entry.get("chunks") or []) if float(x) > 0]
    gap_s = float(timing_entry.get("gap_s", 0.16))
    raw_total = float(timing_entry.get("total_s") or (sum(chunk_durs) + gap_s * max(0, len(chunk_durs) - 1)))
    if not chunk_durs or raw_total <= 0:
        return []

    sentences = [p.strip() for p in re.split(r"(?<=[।!?\.])\s+", narration.strip()) if p.strip()]
    texts: list[str]
    if len(sentences) == len(chunk_durs):
        texts = sentences
    else:
        words = narration.split()
        if not words:
            return []
        dur_sum = sum(chunk_durs)
        texts = []
        w_idx = 0
        for ci, cd in enumerate(chunk_durs):
            if ci == len(chunk_durs) - 1:
                take = words[w_idx:]
            else:
                share = max(1, int(round(len(words) * (cd / dur_sum))))
                take = words[w_idx : w_idx + share]
                w_idx += len(take)
            texts.append(" ".join(take))

    segs = []
    cur = 0.0
    for ci, (txt, cd) in enumerate(zip(texts, chunk_durs)):
        if ci > 0:
            cur += gap_s
        if txt.strip():
            segs.append({"start": cur, "end": cur + cd, "text": txt.strip()})
        cur += cd
    return _scale_segments(segs, raw_total, audio_dur)


def trim_silence(mp3_path: Path, is_villain: bool = False) -> None:
    tmp_path = mp3_path.with_suffix(".trim.mp3")
    af = (
        "silenceremove=start_periods=1:start_silence=0.06:start_threshold=-42dB,"
        "areverse,silenceremove=start_periods=1:start_silence=0.10:start_threshold=-42dB,areverse"
    )
    if is_villain:
        af += ",bass=g=3:f=140"
    cmd = [
        "ffmpeg", "-y", "-i", str(mp3_path),
        "-af", af,
        "-c:a", "libmp3lame", "-q:a", "3", str(tmp_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 800:
        tmp_path.replace(mp3_path)
    elif tmp_path.exists():
        tmp_path.unlink(missing_ok=True)


def get_audio_duration(path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        str(path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


def fmt_ass_time(sec: float) -> str:
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def wrap_caption(text: str, max_chars: int = 52) -> str:
    words = text.split()
    lines, cur, length = [], [], 0
    for w in words:
        if length + len(w) + (1 if cur else 0) > max_chars:
            lines.append(" ".join(cur))
            cur, length = [w], len(w)
        else:
            cur.append(w)
            length += len(w) + (1 if len(cur) > 1 else 0)
    if cur:
        lines.append(" ".join(cur))
    return r"\N".join(lines[:2])


def fmt_srt_time(sec: float) -> str:
    ms_total = max(0, int(round(sec * 1000)))
    h, rem = divmod(ms_total, 3600000)
    m, rem = divmod(rem, 60000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _scene_caption_events(sc: dict, scene_start: float) -> list[tuple[float, float, str]]:
    dur = float(sc["duration"])
    segs = sc.get("caption_segments") or []
    events: list[tuple[float, float, str]] = []
    if segs:
        for seg in segs:
            words = str(seg.get("text", "")).split()
            if not words:
                continue
            s0 = scene_start + float(seg.get("start", 0.0))
            s1 = scene_start + float(seg.get("end", dur))
            span = max(0.2, s1 - s0)
            chunks = [" ".join(words[i : i + 14]) for i in range(0, len(words), 14)]
            step = span / len(chunks)
            for ci, ch in enumerate(chunks):
                st = s0 + ci * step
                en = s1 if ci == len(chunks) - 1 else st + step
                events.append((st, en, ch))
        if events:
            return events

    words = str(sc.get("narration", "")).split()
    if not words:
        return []
    chunks = [" ".join(words[i : i + 14]) for i in range(0, len(words), 14)]
    step = dur / len(chunks)
    for ci, ch in enumerate(chunks):
        st = scene_start + ci * step
        en = scene_start + dur if ci == len(chunks) - 1 else st + step
        events.append((st, en, ch))
    return events


def write_srt_subtitles(scenes: list[dict], out_path: Path) -> None:
    blocks = []
    cursor = 0.0
    idx = 1
    for sc in scenes:
        dur = float(sc["duration"])
        events = _scene_caption_events(sc, cursor)
        if events:
            for st, en, txt in events:
                blocks.append(f"{idx}\n{fmt_srt_time(st)} --> {fmt_srt_time(en)}\n{txt}\n")
                idx += 1
        cursor += dur
    out_path.write_text("\n".join(blocks), encoding="utf-8")


def write_ass_subtitles(scenes: list[dict], out_path: Path, width: int, height: int) -> None:
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,44,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,80,80,58,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header.strip()]
    cursor = 0.0
    for sc in scenes:
        dur = float(sc["duration"])
        for st, en, ch in _scene_caption_events(sc, cursor):
            lines.append(f"Dialogue: 0,{fmt_ass_time(st)},{fmt_ass_time(en)},Default,,0,0,0,,{wrap_caption(ch)}")
        cursor += dur
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _load_json_dict(path: Path) -> dict:
    if not path.exists():
        return {}
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _load_trimmed_set(marker: Path) -> set[str]:
    if not marker.exists():
        return set()
    try:
        items = json.loads(marker.read_text(encoding="utf-8"))
        return set(items) if isinstance(items, list) else set()
    except Exception:
        return set()


def _save_trimmed_set(marker: Path, trimmed: set[str]) -> None:
    marker.write_text(json.dumps(sorted(trimmed), indent=2) + "\n", encoding="utf-8")


def run(episode_dir: Path, force: bool = False) -> None:
    ep_json = episode_dir / "episode.json"
    data = json.loads(ep_json.read_text(encoding="utf-8"))
    audio_dir = episode_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)
    lang = get_episode_lang(data, episode_dir)

    trimmed_marker = audio_dir / ".trimmed_scenes.json"
    trimmed = _load_trimmed_set(trimmed_marker)
    hi_timings = _load_json_dict(audio_dir / "scene_timings.json") if lang == "hi" else {}

    engine_label = "Kokoro-82M" if lang == "en" else "Indic Parler-TTS (Kaggle T4 x2)"
    print(f"[VO] Episode={episode_dir.name} | lang={lang} | engine={engine_label}", flush=True)

    missing_hi: list[int] = []
    synced_count = 0
    for sc in data["scenes"]:
        sid = int(sc["id"])
        speaker = (sc.get("speaker") or "narrator").strip().lower()
        mp3_path = audio_dir / f"scene_{sid:02d}.mp3"
        has_valid = mp3_path.exists() and mp3_path.stat().st_size > 1000
        raw_segs: list[dict] = []
        raw_dur = 0.0

        if lang == "hi":
            if not has_valid:
                missing_hi.append(sid)
                continue
            if mp3_path.name not in trimmed:
                trim_silence(mp3_path, is_villain=(speaker == "villain"))
                trimmed.add(mp3_path.name)
                print(f"[VO] Ready Hindi Parler-TTS {mp3_path.name} ({speaker})", flush=True)
            else:
                print(f"[VO] Reusing trimmed {mp3_path.name}", flush=True)
            audio_dur = get_audio_duration(mp3_path)
            segs = map_hi_segments(str(sc.get("narration", "")), hi_timings.get(str(sid)), audio_dur)
            if segs:
                sc["caption_segments"] = segs
                synced_count += 1
        else:
            if force or not has_valid:
                print(f"[VO] Scene {sid:02d} ({speaker}) via Kokoro-82M...", flush=True)
                used_voice, raw_segs, raw_dur = synthesize_kokoro_en(sc["narration"], mp3_path, speaker)
                trim_silence(mp3_path, is_villain=(speaker == "villain"))
                trimmed.add(mp3_path.name)
                print(f"  [VO] Saved {mp3_path.name} ({used_voice})", flush=True)
            elif mp3_path.name not in trimmed:
                trim_silence(mp3_path, is_villain=(speaker == "villain"))
                trimmed.add(mp3_path.name)
                print(f"[VO] Trimmed existing {mp3_path.name}", flush=True)
            else:
                print(f"[VO] Reusing {mp3_path.name}", flush=True)
            audio_dur = get_audio_duration(mp3_path)
            if raw_segs:
                sc["caption_segments"] = _scale_segments(raw_segs, raw_dur, audio_dur)
                synced_count += 1

        sc["audio_file"] = mp3_path.name
        sc["duration"] = round(audio_dur + get_pause_after(sc), 3)

    if missing_hi:
        raise RuntimeError(
            f"Missing Indic Parler-TTS Hindi audio for {len(missing_hi)} scene(s): {missing_hi[:15]}. "
            "Run scripts/run_kaggle_batch.py first (legacy cloud TTS has been permanently removed)."
        )

    _save_trimmed_set(trimmed_marker, trimmed)
    ep_json.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    write_ass_subtitles(data["scenes"], audio_dir / "captions.ass", int(data.get("width", 1920)), int(data.get("height", 1080)))
    write_srt_subtitles(data["scenes"], audio_dir / "captions.srt")
    total = sum(s["duration"] for s in data["scenes"])
    print(f"[VO] Done! Engine={engine_label} | Total: {total:.1f}s ({total/60:.2f} min) | Chunk-synced scenes: {synced_count}/{len(data['scenes'])}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    run(Path(__file__).resolve().parent.parent / "episodes" / args.episode, force=args.force)


if __name__ == "__main__":
    main()
