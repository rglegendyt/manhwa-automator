"""One-command runner for a manhwa episode (lossless WAV voice -> oversampled crossfaded MP4)."""
import argparse
import subprocess
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Run full manhwa video assembly pipeline.")
    parser.add_argument("--episode", default="ep01", help="Episode folder name (default: ep01)")
    parser.add_argument("--force-vo", action="store_true", help="Regenerate voiceover WAVs")
    parser.add_argument("--fade", type=float, default=0.6, help="Crossfade duration in seconds (default: 0.6)")
    parser.add_argument("--burn-captions", action="store_true", help="Burn ASS captions onto video (default: off; use soft CC)")
    args = parser.parse_args()

    scripts_dir = Path(__file__).resolve().parent
    py = sys.executable

    sfx_dir = scripts_dir.parent / "assets" / "sfx"
    if not (sfx_dir / "system_chime.wav").exists():
        subprocess.run([py, str(scripts_dir / "init_starter_sfx.py")], check=True)

    vo_cmd = [py, str(scripts_dir / "02_generate_voice.py"), "--episode", args.episode]
    if args.force_vo:
        vo_cmd.append("--force")
    subprocess.run(vo_cmd, check=True)

    asm_cmd = [py, str(scripts_dir / "05_assemble_video.py"), "--episode", args.episode, "--fade", str(args.fade)]
    if args.burn_captions:
        asm_cmd.append("--burn-captions")
    subprocess.run(asm_cmd, check=True)


if __name__ == "__main__":
    main()
