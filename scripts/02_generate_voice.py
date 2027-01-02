"""Generate per-scene lossless PCM WAV voiceover (Kokoro-82M for EN, Kaggle Indic Parler-TTS WAV for HI) with single-pass silence trim & chunk-synced ASS/SRT subtitles."""
import argparse
import json
import re
import subprocess
from pathlib import Path

import numpy as np

SAMPLE_RATE = 44100

# Kokoro-82M English cast: (lang_code, voice_id, speed)
KOKORO_EN_CAST = {
    "narrator":  ("a", "am_michael", 1.04),
    "male_lead": ("a", "am_fenrir",  1.06),
    "female":    ("a", "af_heart",   1.02),
    "villain":   ("a", "am_onyx",    0.95),
    "ally":      ("b", "bf_emma",    1.02),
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


def synthesize_kokoro_en(text: str, out_wav: Path, speaker: str) -> tuple[str, list[dict], float]:
    """Synthesize English speech via Kokoro-82M directly to lossless PCM_16 WAV (no intermediate MP3)."""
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

    out_wav.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(out_wav), np.clip(full, -1.0, 1.0), 24000, subtype="PCM_16")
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


def trim_silence_to_wav(src_path: Path, dst_wav: Path, is_villain: bool = False) -> None:
    """Losslessly convert/trim dead air into 44.1kHz mono PCM_16 WAV with gentle 8ms anti-click fades."""
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_wav.with_suffix(".trim.wav")
    af = (
        "silenceremove=start_periods=1:start_silence=0.06:start_threshold=-42dB,"
        "areverse,silenceremove=start_periods=1:start_silence=0.10:start_threshold=-42dB,areverse,"
        f"aresample={SAMPLE_RATE},highpass=f=60,"
        "afade=t=in:d=0.008,areverse,afade=t=in:d=0.008,areverse"
    )
    if is_villain:
        af += ",bass=g=3:f=140"
    cmd = [
        "ffmpeg", "-y", "-i", str(src_path),
        "-af", af,
        "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
        str(tmp_path),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 1200:
        tmp_path.replace(dst_wav)
    else:
        tmp_path.unlink(missing_ok=True)
        # Safe fallback without silence trim (still lossless PCM WAV)
        subprocess.run(
            ["ffmpeg", "-y", "-i", str(src_path), "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le", str(dst_wav)],
            check=True,
            capture_output=True,
            text=True,
        )


def trim_silence(audio_path: Path, is_villain: bool = False) -> None:
    """In-place lossless WAV trim helper (also preserves compatibility for smoke tests)."""
    trim_silence_to_wav(audio_path, audio_path, is_villain=is_villain)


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


def _find_existing_raw(audio_dir: Path, sid: int) -> Path | None:
    for ext in (".wav", ".flac", ".mp3"):
        cand = audio_dir / f"scene_{sid:02d}{ext}"
        if cand.exists() and cand.stat().st_size > 1000:
            return cand
    return None


def run(episode_dir: Path, force: bool = False) -> None:
    ep_json = episode_dir / "episode.json"
    data = json.loads(ep_json.read_text(encoding="utf-8"))
    audio_dir = episode_dir / "audio"
    clean_dir = audio_dir / "_clean"
    audio_dir.mkdir(parents=True, exist_ok=True)
    clean_dir.mkdir(parents=True, exist_ok=True)
    lang = get_episode_lang(data, episode_dir)

    hi_timings = _load_json_dict(audio_dir / "scene_timings.json") if lang == "hi" else {}
    engine_label = "Kokoro-82M (lossless WAV)" if lang == "en" else "Indic Parler-TTS (Kaggle lossless WAV)"
    print(f"[VO] Episode={episode_dir.name} | lang={lang} | engine={engine_label}", flush=True)

    missing_hi: list[int] = []
    synced_count = 0
    for sc in data["scenes"]:
        sid = int(sc["id"])
        speaker = (sc.get("speaker") or "narrator").strip().lower()
        raw_wav = audio_dir / f"scene_{sid:02d}.wav"
        clean_wav = clean_dir / f"scene_{sid:02d}.wav"
        raw_segs: list[dict] = []
        raw_dur = 0.0

        if lang == "hi":
            src = _find_existing_raw(audio_dir, sid)
            if src is None:
                missing_hi.append(sid)
                continue
            if force or not clean_wav.exists():
                trim_silence_to_wav(src, clean_wav, is_villain=(speaker == "villain"))
                print(f"[VO] Prepared lossless Hindi {clean_wav.name} from {src.name} ({speaker})", flush=True)
            else:
                print(f"[VO] Reusing lossless {clean_wav.name}", flush=True)
            audio_dur = get_audio_duration(clean_wav)
            segs = map_hi_segments(str(sc.get("narration", "")), hi_timings.get(str(sid)), audio_dur)
            if segs:
                sc["caption_segments"] = segs
                synced_count += 1
        else:
            existing = _find_existing_raw(audio_dir, sid)
            if force or existing is None:
                print(f"[VO] Scene {sid:02d} ({speaker}) via Kokoro-82M (lossless WAV)...", flush=True)
                used_voice, raw_segs, raw_dur = synthesize_kokoro_en(sc["narration"], raw_wav, speaker)
                trim_silence_to_wav(raw_wav, clean_wav, is_villain=(speaker == "villain"))
                print(f"  [VO] Saved lossless {raw_wav.name} ({used_voice})", flush=True)
            else:
                if force or not clean_wav.exists():
                    trim_silence_to_wav(existing, clean_wav, is_villain=(speaker == "villain"))
                print(f"[VO] Reusing {existing.name} -> lossless {clean_wav.name}", flush=True)
            audio_dur = get_audio_duration(clean_wav)
            if raw_segs:
                sc["caption_segments"] = _scale_segments(raw_segs, raw_dur, audio_dur)
                synced_count += 1

        # Store clean lossless WAV relative path so 05_assemble_video mixes zero-loss PCM until final AAC export
        sc["audio_file"] = f"_clean/{clean_wav.name}"
        sc["duration"] = round(audio_dur + get_pause_after(sc), 3)

    if missing_hi:
        raise RuntimeError(
            f"Missing Indic Parler-TTS Hindi audio for {len(missing_hi)} scene(s): {missing_hi[:15]}. "
            "Run scripts/run_kaggle_batch.py first (legacy cloud TTS has been permanently removed)."
        )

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
