"""Trigger Kaggle T4 x2 notebook remotely (SDXL images + Indic Parler-TTS Hindi audio + chunk timings), poll until COMPLETE, and extract all outputs."""
import argparse
import base64
import hashlib
import json
import os
import subprocess
import time
import zipfile
from pathlib import Path


def run(cmd: list[str]) -> str:
    res = subprocess.run(cmd, capture_output=True, text=True)
    if res.returncode != 0:
        detail = ((res.stdout or "") + "\n" + (res.stderr or "")).strip()
        raise RuntimeError(f"Command failed: {' '.join(cmd)}\n{detail}")
    return res.stdout.strip()


def _convert_to_mp3(src_bytes: bytes, ext: str, dst_mp3: Path) -> None:
    tmp_src = dst_mp3.with_suffix(ext)
    tmp_src.write_bytes(src_bytes)
    try:
        res = subprocess.run(
            ["ffmpeg", "-y", "-i", str(tmp_src), "-c:a", "libmp3lame", "-q:a", "3", str(dst_mp3)],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0 or not dst_mp3.exists() or dst_mp3.stat().st_size < 1000:
            raise RuntimeError(f"Failed converting {tmp_src.name} to MP3:\n{res.stderr[-600:]}")
    finally:
        tmp_src.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    parser.add_argument("--timeout-min", type=int, default=180)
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
    char_sheet = ep_data.get("characters") or {}
    if char_sheet:
        injected = 0
        for sc in ep_data.get("scenes", []):
            keys = sc.get("characters") or []
            locks = [f"{k}: {char_sheet[k]}" for k in keys if k in char_sheet]
            if locks and "[CHARACTER LOCK:" not in sc.get("image_prompt", ""):
                sc["image_prompt"] = f"{sc.get('image_prompt', '').strip()}. [CHARACTER LOCK: {'; '.join(locks)}]"
                injected += 1
        base_seed_src = f"{ep_data.get('series_title', 'manhwa')}|{sorted(char_sheet.keys())}"
        base_seed = int(hashlib.sha256(base_seed_src.encode("utf-8")).hexdigest()[:8], 16) % 2147483000
        for sc in ep_data.get("scenes", []):
            sc.setdefault("seed", base_seed + int(sc.get("id", 0)) % 100)
        print(f"[KG] Applied character lock to {injected} prompts & locked series seed={base_seed}.", flush=True)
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

    print(f"[KG] Pushing kernel {kernel_slug} (GPU T4 x2: SDXL images + Indic Parler-TTS Hindi)...", flush=True)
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
    timings_found = False
    with zipfile.ZipFile(zips[0], "r") as zf:
        for member in zf.namelist():
            norm = member.replace("\\", "/")
            name = Path(norm).name
            if (name.startswith("shot_") or name == "thumbnail_bg.png") and name.endswith(".png"):
                target = img_dir / name
                if not target.exists():
                    target.write_bytes(zf.read(member))
            elif name == "scene_timings.json":
                (audio_dir / "scene_timings.json").write_bytes(zf.read(member))
                timings_found = True
            elif (norm.startswith("audio_hi/") or name.startswith("scene_")) and Path(name).suffix.lower() in (".mp3", ".flac", ".wav"):
                dst_mp3 = audio_dir / (Path(name).stem + ".mp3")
                raw_bytes = zf.read(member)
                if name.lower().endswith(".mp3"):
                    dst_mp3.write_bytes(raw_bytes)
                else:
                    _convert_to_mp3(raw_bytes, Path(name).suffix.lower(), dst_mp3)
                extracted_audio += 1

    extracted_images = len(list(img_dir.glob("shot_*.png")))
    expected_scenes = len(ep_data.get("scenes") or [])
    if extracted_images == 0:
        raise RuntimeError(f"No shot_*.png images extracted into {img_dir} — aborting before render!")
    valid_audio = sum(1 for sc in (ep_data.get("scenes") or []) if (audio_dir / f"scene_{int(sc['id']):02d}.mp3").exists() and (audio_dir / f"scene_{int(sc['id']):02d}.mp3").stat().st_size > 1000)
    print(f"[KG] Extracted {extracted_images} images & {valid_audio}/{expected_scenes} Indic Parler-TTS Hindi clips (zip entries: {extracted_audio}, timings_json={timings_found}).", flush=True)
    if valid_audio < expected_scenes:
        raise RuntimeError(f"Expected {expected_scenes} Indic Parler-TTS Hindi audio clips, found only {valid_audio} in {audio_dir}.")


if __name__ == "__main__":
    main()
