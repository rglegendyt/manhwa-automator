# Manhwa Automator (Standalone)

Automated Python + FFmpeg pipeline for Hindi & English AI Manhwa / System Drama YouTube episodes (`1920x1080`, `30fps`, `-14 LUFS`), with GitHub Actions + Kaggle `T4 x2` cloud automation.

## Quickstart
```powershell
.\.venv\Scripts\python.exe scripts\run_episode.py --episode ep01
```

## GitHub Actions Secrets Required (PC-Free Daily Runs)
Add these under **Settings -> Secrets and variables -> Actions**:
- `KAGGLE_USERNAME`
- `KAGGLE_KEY`
- `YT_TOKEN_HI`
- `YT_TOKEN_EN`
