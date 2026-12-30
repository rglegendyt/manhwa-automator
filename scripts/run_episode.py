"""One-command runner for a manhwa episode."""
import argparse
import subprocess
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description="Run full MVP manhwa video assembly pipeline.")
    parser.add_argument("--episode", default="ep01", help="Episode folder name (default: ep01)")
    parser.add_argument("--force-vo", action="store_true", help="Regenerate voiceover MP3s")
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

    subprocess.run([py, str(scripts_dir / "05_assemble_video.py"), "--episode", args.episode], check=True)


if __name__ == "__main__":
    main()
