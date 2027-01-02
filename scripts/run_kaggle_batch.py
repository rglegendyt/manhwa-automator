"""Trigger Kaggle T4 x2 notebook remotely (manhwa SDXL images + lossless Indic Parler-TTS Hindi WAV + chunk timings), poll until COMPLETE, and extract all outputs."""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import time
import zipfile
from pathlib import Path


_APOCALYPSE_RE = re.compile(
    r"\b(frozen apocalypse|deadly heatwave|bunker|snow-buried|zombie|post-apocalyptic|wasteland|monster horde)\b",
    re.I,
)
_FEMALE_RE = re.compile(r"\b(1girl|woman|female|lady|ponytail|dress(?!\s+shirt)|pant-?suit|stiletto|skirt|blouse)\b", re.I)
_SUBJECT_RE = re.compile(r"\b(no humans|1boy|1girl|2boys|2girls|3boys|3girls|multiple boys|multiple girls|crowd)\b", re.I)
_NAME_STOPWORDS = {
    "the", "tall", "lean", "broad", "young", "older", "cold", "sharp", "rich", "poor",
    "wealthy", "mysterious", "male", "female", "elegant", "handsome", "slim", "dark",
    "short", "long", "messy", "slicked", "boy", "girl", "man", "woman", "wearing",
}
_POISON_REPL_GROUNDED = [
    (re.compile(r"\bgold(?:en)?\s+tiger\s+(?:lapel\s+)?pin\b", re.I), "small gold lapel pin"),
    (re.compile(r"\btiger\s+(?:lapel\s+)?pin\b", re.I), "small gold lapel pin"),
    (re.compile(r"\bglowing\s+holographic\s+system\s+wrist\s+interface\b", re.I), "black wristwatch"),
    (re.compile(r"\bholographic\s+system\s+wrist\s+interface\b", re.I), "black wristwatch"),
    (re.compile(r"\bholographic\s+wrist\s+interface\b", re.I), "black wristwatch"),
    (re.compile(r"\bholographic\s+interface\b", re.I), "blue digital screen"),
    (re.compile(r"\bholographic\b", re.I), "glowing blue"),
    (re.compile(r"\bexecutive\s+encrypted\s+ledger\s+tablet\b", re.I), "black tablet"),
    (re.compile(r"\bencrypted\s+ledger\s+tablet\b", re.I), "black tablet"),
    (re.compile(r"\bencrypted\s+", re.I), ""),
    (re.compile(r"\bcyberpunk\s+alley\b", re.I), "rainy city street"),
    (re.compile(r"\bcyberpunk\b", re.I), "modern night"),
]


def is_grounded_drama(ep_data: dict) -> bool:
    blob = " ".join(
        [
            str(ep_data.get("series_title") or ""),
            str(ep_data.get("episode_title") or ""),
            str(ep_data.get("last_cliffhanger") or ""),
            str(ep_data.get("cliffhanger_summary") or ""),
        ]
    )
    return not bool(_APOCALYPSE_RE.search(blob))


def extract_banned_names(char_sheet: dict) -> list[str]:
    names: list[str] = []
    for raw in (char_sheet or {}).values():
        txt = str(raw or "").strip()
        # Match leading "Devraj (24):" or "Vikram Singhania (38):" or "Kavya Verma:"
        m = re.match(r"^\s*([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\s*(?:\(\d{1,3}\))?\s*:", txt)
        if not m:
            continue
        for tok in m.group(1).split():
            tl = tok.lower()
            if len(tl) >= 3 and tl not in _NAME_STOPWORDS and tok not in names:
                names.append(tok)
    return sorted(names, key=len, reverse=True)


def sanitize_visual_tags(text: str, banned_names: list[str], grounded: bool = True) -> str:
    s = str(text or "")
    # Strip any legacy [CHARACTER LOCK: ...] chunk completely
    s = re.sub(r"\[CHARACTER LOCK:[^\]]*\]", " ", s, flags=re.I)
    # Remove name prefixes like "Devraj (24):" or "Vikram Singhania (38):"
    s = re.sub(r"^\s*[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2}\s*(?:\(\d{1,3}\))?\s*:\s*", "", s)
    # Remove bracket wrappers, age parens, colons, semicolons that confuse Compel / Danbooru taggers
    s = re.sub(r"\(\s*\d{1,3}\s*\)", " ", s)
    s = re.sub(r"[\[\]{}]", " ", s)
    s = re.sub(r"[:;]", ", ", s)
    for nm in banned_names:
        s = re.sub(rf"\b{re.escape(nm)}\b", " ", s, flags=re.I)
    if grounded:
        for pat, repl in _POISON_REPL_GROUNDED:
            s = pat.sub(repl, s)
    s = re.sub(r"\bwearing\s+(?:a|an)\s+", "", s, flags=re.I)
    s = re.sub(r"\bholding\s+(?:a|an)\s+", "holding ", s, flags=re.I)
    s = re.sub(r"\s*,\s*,+", ", ", s)
    s = re.sub(r"\s+", " ", s)
    # Deduplicate comma-separated tags while preserving order
    parts = []
    seen = set()
    for p in s.split(","):
        tok = p.strip(" .")
        key = tok.lower()
        if tok and key not in seen:
            seen.add(key)
            parts.append(tok)
    return ", ".join(parts)


def enforce_subject_count(prompt_tags: str, char_keys: list[str], clean_chars: dict) -> str:
    low = prompt_tags.lower()
    if "no humans" in low:
        return prompt_tags
    valid = [c for c in (char_keys or []) if c in clean_chars]
    if not valid:
        return prompt_tags
    if len(valid) == 1:
        is_fem = bool(_FEMALE_RE.search(clean_chars[valid[0]]))
        wanted = "1girl, solo" if is_fem else "1boy, solo"
        if _SUBJECT_RE.search(low):
            return prompt_tags
        return f"{wanted}, {prompt_tags}" if prompt_tags else wanted
    pair = valid[:2]
    n_fem = sum(1 for k in pair if _FEMALE_RE.search(clean_chars[k]))
    if n_fem == 2:
        count_tag = "2girls"
    elif n_fem == 1:
        count_tag = "1boy, 1girl"
    else:
        count_tag = "2boys"
    # Remove misleading or mismatched count/solo tags from 2-character scenes
    cleaned = re.sub(r"\b(solo|2boys|2girls|1boy,\s*1girl|1girl,\s*1boy|1boy|1girl)\s*,?\s*", "", prompt_tags, flags=re.I).strip(" ,")
    return f"{count_tag}, {cleaned}" if cleaned else count_tag


def run(cmd: list[str]) -> str:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        detail = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{detail}")
    return res.stdout.strip()


def _extract_lossless_wav(src_bytes: bytes, ext: str, dst_wav: Path) -> None:
    if ext == ".wav":
        dst_wav.write_bytes(src_bytes)
        return
    tmp_src = dst_wav.with_suffix(ext)
    tmp_src.write_bytes(src_bytes)
    try:
        res = subprocess.run(
            ["ffmpeg", "-y", "-i", str(tmp_src), "-ac", "1", "-ar", "44100", "-c:a", "pcm_s16le", str(dst_wav)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0 or not dst_wav.exists() or dst_wav.stat().st_size < 1200:
            raise RuntimeError(f"Failed converting {tmp_src.name} to lossless WAV:\n{res.stderr[-600:]}")
    finally:
        tmp_src.unlink(missing_ok=True)


def _shot_sort_key(path: Path) -> tuple[int, str]:
    m = re.search(r"(\d+)", path.stem)
    return (int(m.group(1)) if m else 999999, path.name)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    parser.add_argument("--timeout-min", type=int, default=240)
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    ep_dir = root / "episodes" / args.episode
    img_dir = ep_dir / "images"
    audio_dir = ep_dir / "audio"
    img_dir.mkdir(parents=True, exist_ok=True)
    audio_dir.mkdir(parents=True, exist_ok=True)

    kg_local = root / "secrets" / "kaggle.json"
    if kg_local.exists() and not os.environ.get("KAGGLE_USERNAME"):
        creds = json.loads(kg_local.read_text(encoding="utf-8"))
        os.environ["KAGGLE_USERNAME"] = creds["username"]
        os.environ["KAGGLE_KEY"] = creds["key"]

    username = os.environ.get("KAGGLE_USERNAME", "").strip()
    key = os.environ.get("KAGGLE_KEY", "").strip()
    if not username or not key:
        raise SystemExit("Missing KAGGLE_USERNAME / KAGGLE_KEY.")
    if key.startswith("KGAT_"):
        os.environ["KAGGLE_API_TOKEN"] = key
        os.environ.pop("KAGGLE_KEY", None)

    kernel_slug = f"{username}/manhwa-t4x2-generator"

    nb = json.loads((root / "kaggle_t4x2_generate_images.ipynb").read_text(encoding="utf-8"))
    ep_data = json.loads((ep_dir / "episode.json").read_text(encoding="utf-8"))
    ep_data["sdxl_model"] = (
        os.environ.get("SDXL_MODEL", "John6666/mam-max-manhwa-v1-sdxl").strip()
        or "John6666/mam-max-manhwa-v1-sdxl"
    )
    char_sheet = ep_data.get("characters") or {}
    grounded = is_grounded_drama(ep_data)
    ep_data["visual_mode"] = "grounded_drama" if grounded else "survival_apocalypse"
    ep_data.setdefault("ip_adapter_scale", float(os.environ.get("IP_ADAPTER_SCALE", "0.50")))
    ep_data.setdefault("dual_ip_adapter_scale", float(os.environ.get("DUAL_IP_ADAPTER_SCALE", "0.42")))
    banned_names = extract_banned_names(char_sheet)
    clean_chars = {k: sanitize_visual_tags(v, banned_names, grounded=grounded) for k, v in char_sheet.items()}
    ep_data["characters"] = clean_chars
    if clean_chars:
        cleaned_count = 0
        for sc in ep_data.get("scenes", []):
            keys = [c for c in (sc.get("characters") or []) if c in clean_chars]
            raw_p = sanitize_visual_tags(sc.get("image_prompt", ""), banned_names, grounded=grounded)
            sc["image_prompt"] = enforce_subject_count(raw_p, keys, clean_chars)
            cleaned_count += 1
        if ep_data.get("thumbnail_prompt"):
            t_chars = [c for c in (ep_data.get("thumbnail_chars") or ["villain", "mc"]) if c in clean_chars][:2]
            if not t_chars:
                t_chars = list(clean_chars.keys())[:2]
            ep_data["thumbnail_chars"] = t_chars
            tp = sanitize_visual_tags(ep_data["thumbnail_prompt"], banned_names, grounded=grounded)
            ep_data["thumbnail_prompt"] = enforce_subject_count(tp, t_chars, clean_chars)
        base_seed_src = f"{ep_data.get('series_title', 'manhwa')}|{sorted(clean_chars.keys())}"
        base_seed = int(hashlib.sha256(base_seed_src.encode("utf-8")).hexdigest()[:8], 16) % 2147483000
        ep_data["base_seed"] = base_seed
        for sc in ep_data.get("scenes", []):
            sc.setdefault("seed", base_seed + int(sc.get("id", 0)) % 100)
        print(
            f"[KG] Sanitized {cleaned_count} Danbooru prompts (mode={ep_data['visual_mode']}, "
            f"stripped_names={banned_names}, no [CHARACTER LOCK] prose, base_seed={base_seed}).",
            flush=True,
        )

    ep_b64 = base64.b64encode(json.dumps(ep_data, ensure_ascii=False).encode("utf-8")).decode("ascii")
    inject_cell = {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": [
            "import base64\n",
            "from pathlib import Path\n",
            f"Path('/kaggle/working/episode.json').write_bytes(base64.b64decode('{ep_b64}'))\n",
            "print('Embedded episode.json ready!')\n",
        ],
    }
    nb["cells"].insert(0, inject_cell)

    stage_k = root / "episodes" / args.episode / "output" / "_kg_kernel"
    stage_k.mkdir(parents=True, exist_ok=True)
    (stage_k / "kaggle_t4x2_generate_images.ipynb").write_text(json.dumps(nb, indent=2), encoding="utf-8")
    (stage_k / "kernel-metadata.json").write_text(json.dumps({
        "id": kernel_slug,
        "title": "Manhwa T4x2 Generator",
        "code_file": "kaggle_t4x2_generate_images.ipynb",
        "language": "python",
        "kernel_type": "notebook",
        "is_private": True,
        "enable_gpu": True,
        "enable_internet": True,
        "dataset_sources": [],
        "competition_sources": [],
        "kernel_sources": [],
    }, indent=2), encoding="utf-8")

    print(f"[KG] Pushing kernel {kernel_slug} (model={ep_data['sdxl_model']}, lossless Indic Parler-TTS WAV)...", flush=True)
    print(f"[KG] {run(['kaggle', 'kernels', 'push', '-p', str(stage_k)])}", flush=True)

    deadline = time.time() + args.timeout_min * 60
    while time.time() < deadline:
        status_out = run(["kaggle", "kernels", "status", kernel_slug])
        print(f"[KG] {status_out}", flush=True)
        low = status_out.lower()
        if "complete" in low:
            break
        if "error" in low or "cancel" in low:
            err_dir = root / "episodes" / args.episode / "output" / "_kg_err"
            err_dir.mkdir(parents=True, exist_ok=True)
            try:
                run(["kaggle", "kernels", "output", kernel_slug, "-p", str(err_dir)])
                for lf in err_dir.glob("*.log"):
                    print(f"[KG LOG {lf.name}]\n" + "\n".join(lf.read_text(errors="replace").splitlines()[-60:]), flush=True)
            except Exception:
                pass
            raise RuntimeError(f"Kaggle kernel failed: {status_out}")
        time.sleep(30)
    else:
        raise TimeoutError(f"Kaggle kernel timed out after {args.timeout_min} min")

    out_dl = root / "episodes" / args.episode / "output" / "_kg_out"
    out_dl.mkdir(parents=True, exist_ok=True)
    run(["kaggle", "kernels", "output", kernel_slug, "-p", str(out_dl)])

    zips = list(out_dl.glob("*.zip"))
    if not zips:
        raise RuntimeError(f"No zip found in {out_dl}")

    extracted_audio = 0
    extracted_refs = 0
    refs_dir = ep_dir / "refs"
    timings_found = False
    with zipfile.ZipFile(zips[0], "r") as zf:
        for member in zf.namelist():
            norm = member.replace("\\", "/")
            name = Path(norm).name
            if (name.startswith("shot_") or name in ("thumbnail_bg.png", "thumbnail_bg_b.png")) and name.endswith(".png"):
                target = img_dir / name
                if not target.exists():
                    target.write_bytes(zf.read(member))
            elif (norm.startswith("refs/") or name.startswith("ref_")) and name.endswith(".png"):
                refs_dir.mkdir(parents=True, exist_ok=True)
                (refs_dir / name).write_bytes(zf.read(member))
                extracted_refs += 1
            elif name == "scene_timings.json":
                (audio_dir / "scene_timings.json").write_bytes(zf.read(member))
                timings_found = True
            elif (norm.startswith("audio_hi/") or name.startswith("scene_")) and Path(name).suffix.lower() in (".wav", ".flac", ".mp3"):
                dst_wav = audio_dir / (Path(name).stem + ".wav")
                _extract_lossless_wav(zf.read(member), Path(name).suffix.lower(), dst_wav)
                extracted_audio += 1

    extracted_images = len(list(img_dir.glob("shot_*.png")))
    expected_scenes = len(ep_data.get("scenes") or [])
    if extracted_images == 0:
        raise RuntimeError(f"No shot_*.png images extracted into {img_dir} — aborting before render!")
    valid_audio = sum(
        1 for sc in (ep_data.get("scenes") or [])
        if any(
            (audio_dir / f"scene_{int(sc['id']):02d}{ext}").exists()
            and (audio_dir / f"scene_{int(sc['id']):02d}{ext}").stat().st_size > 1200
            for ext in (".wav", ".flac", ".mp3")
        )
    )
    print(f"[KG] Extracted {extracted_images} images, {extracted_refs} IP-Adapter refs & {valid_audio}/{expected_scenes} lossless Indic Parler-TTS Hindi clips (zip entries: {extracted_audio}, timings_json={timings_found}).", flush=True)
    if valid_audio < expected_scenes:
        raise RuntimeError(f"Expected {expected_scenes} Indic Parler-TTS Hindi audio clips, found only {valid_audio} in {audio_dir}.")

    # Deterministic visual QA gate: log panel-grid/corrupt/blank/blurry frames and swap bad thumbnails
    try:
        from image_qa import check_image_quality, pick_best_clean_image

        all_shots = sorted(img_dir.glob("shot_*.png"), key=_shot_sort_key)
        flagged = []
        for sp in all_shots:
            qr = check_image_quality(sp)
            if not qr["ok"]:
                flagged.append((sp.name, qr["score"], qr["issues"]))
        if flagged:
            print(f"[QA] Flagged {len(flagged)}/{len(all_shots)} scene shot(s): {flagged[:12]}", flush=True)
        else:
            print(f"[QA] All {len(all_shots)} scene shots passed deterministic visual QA!", flush=True)

        used_heroes: set[Path] = set()
        for tname in ("thumbnail_bg.png", "thumbnail_bg_b.png"):
            tp = img_dir / tname
            if not tp.exists():
                continue
            tr = check_image_quality(tp)
            print(f"[QA] {tname} -> ok={tr['ok']} score={tr['score']:.1f}/10 issues={tr['issues']}", flush=True)
            if not tr["ok"]:
                best_p, best_r = pick_best_clean_image(all_shots, exclude=used_heroes)
                if best_p and best_r and (best_r["ok"] or best_r["score"] > tr["score"]):
                    backup = tp.with_name(f"{tp.stem}_orig{tp.suffix}")
                    tp.replace(backup)
                    import shutil as _sh
                    _sh.copy2(best_p, tp)
                    used_heroes.add(best_p)
                    print(f"[QA] Replaced defective {tname} with {best_p.name} (score {tr['score']:.1f} -> {best_r['score']:.1f}).", flush=True)
    except Exception as qe:
        print(f"[QA] Warning: visual QA gate skipped ({qe})", flush=True)

    # Reclaim Kaggle download archive and staged notebook immediately (saves ~700 MB for 40-min renders)
    import shutil as _cleanup_sh
    for tmp_dir in (out_dl, stage_k):
        if tmp_dir.exists():
            _cleanup_sh.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
