"""Generate glowing sci-fi HUD thumbnails (1280x720) using full-bleed hero artwork + Playwright HTML/SVG overlay (with full-bleed Pillow fallback)."""
import argparse
import json
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

import base64 as _b64
import html as _html

_HUD_THEMES = {
    "cyan": {
        "frame": "#00E5FF",
        "glow": "rgba(0, 229, 255, 0.72)",
        "bg1": "rgba(18, 128, 168, 0.86)",
        "bg2": "rgba(8, 62, 92, 0.90)",
        "top": "#FFD428",
        "bot": "#FFFFFF",
        "badge_bg": "rgba(0, 170, 210, 0.92)",
    },
    "crimson": {
        "frame": "#FF3B47",
        "glow": "rgba(255, 59, 71, 0.72)",
        "bg1": "rgba(138, 22, 34, 0.86)",
        "bg2": "rgba(62, 9, 16, 0.90)",
        "top": "#FFD428",
        "bot": "#FFFFFF",
        "badge_bg": "rgba(210, 28, 40, 0.92)",
    },
    "gold": {
        "frame": "#FFC83D",
        "glow": "rgba(255, 200, 61, 0.70)",
        "bg1": "rgba(132, 94, 16, 0.86)",
        "bg2": "rgba(66, 44, 6, 0.90)",
        "top": "#FFF3A8",
        "bot": "#FFFFFF",
        "badge_bg": "rgba(210, 152, 20, 0.92)",
    },
}


def pick_hud_theme(text: str) -> str:
    low = (text or "").lower()
    if any(k in low for k in ("system", "oracle", "vault", "tech", "ai ", "level", "awakened", "hack", "quantum", "stock")):
        return "cyan"
    if any(k in low for k in ("revenge", "betray", "fired", "slap", "karma", "destroy", "expose", "humiliat", "trap", "dead", "murder", "nikal", "badla")):
        return "crimson"
    if any(k in low for k in ("billionaire", "millionaire", "crore", "lakh", "tycoon", "empire", "owner", "ceo", "auction", "diamond", "rich", "gold", "maalik")):
        return "gold"
    return "cyan"


def build_hud_html(img_path: Path, top_text: str, bot_text: str, theme_name: str = "cyan", badge_text: str = "") -> str:
    th = _HUD_THEMES.get(theme_name, _HUD_THEMES["cyan"])
    raw = img_path.read_bytes()
    mime = "image/jpeg" if img_path.suffix.lower() in (".jpg", ".jpeg") else ("image/webp" if img_path.suffix.lower() == ".webp" else "image/png")
    img_uri = f"data:{mime};base64,{_b64.b64encode(raw).decode('ascii')}"
    t_esc = _html.escape(top_text.strip())
    b_esc = _html.escape(bot_text.strip())
    badge_html = ""
    if badge_text.strip():
        badge_html = f'<div class="ep-badge">{_html.escape(badge_text.strip())}</div>'
    return f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Anton&family=Montserrat:wght@900&display=swap">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: 1280px; height: 720px; overflow: hidden; background: #070b12; }}
  .stage {{ position: relative; width: 1280px; height: 720px; overflow: hidden; }}
  .hero {{
    position: absolute; inset: 0; width: 100%; height: 100%;
    object-fit: cover; object-position: 35% 22%;
    filter: contrast(1.16) saturate(1.22) brightness(1.02);
  }}
  .vignette {{
    position: absolute; inset: 0;
    background:
      radial-gradient(ellipse at 28% 40%, rgba(0,0,0,0) 46%, rgba(4,8,16,0.58) 100%),
      linear-gradient(135deg, rgba(0,0,0,0) 50%, rgba(4,10,20,0.42) 100%);
  }}
  .ep-badge {{
    position: absolute; top: 26px; left: 26px;
    padding: 8px 20px;
    font-family: "Montserrat", "DejaVu Sans", sans-serif;
    font-weight: 900; font-size: 24px; letter-spacing: 1.5px; color: #fff;
    background: {th["badge_bg"]};
    border: 2px solid {th["frame"]};
    clip-path: polygon(10px 0, 100% 0, calc(100% - 10px) 100%, 0 100%);
    box-shadow: 0 0 16px {th["glow"]};
    text-shadow: 0 2px 6px rgba(0,0,0,0.85);
  }}
  .hud-wrap {{
    position: absolute; right: 34px; bottom: 32px;
    width: 560px; height: 268px;
    filter: drop-shadow(0 0 16px {th["glow"]}) drop-shadow(0 6px 20px rgba(0,0,0,0.75));
  }}
  .hud-svg {{ position: absolute; inset: 0; width: 100%; height: 100%; }}
  .hud-text {{
    position: absolute; inset: 22px 28px;
    display: flex; flex-direction: column;
    justify-content: center; align-items: center;
    text-align: center; gap: 4px;
  }}
  .line {{
    font-family: "Montserrat", "Anton", "DejaVu Sans", "Liberation Sans", sans-serif;
    font-weight: 900; text-transform: uppercase;
    white-space: nowrap; line-height: 1.02;
    paint-order: stroke fill;
  }}
  .top {{
    font-size: 62px; color: {th["top"]};
    -webkit-text-stroke: 8px #071018;
    text-shadow: 0 4px 10px rgba(0,0,0,0.85);
  }}
  .bot {{
    font-size: 76px; color: {th["bot"]};
    -webkit-text-stroke: 9px #071018;
    text-shadow: 0 5px 12px rgba(0,0,0,0.92);
  }}
</style>
</head>
<body>
<div class="stage">
  <img class="hero" src="{img_uri}" alt="bg">
  <div class="vignette"></div>
  {badge_html}
  <div class="hud-wrap">
    <svg class="hud-svg" viewBox="0 0 560 268" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <linearGradient id="glass" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="{th["bg1"]}"/>
          <stop offset="100%" stop-color="{th["bg2"]}"/>
        </linearGradient>
        <pattern id="scan" width="4" height="6" patternUnits="userSpaceOnUse">
          <rect width="4" height="2" fill="rgba(255,255,255,0.04)"/>
        </pattern>
      </defs>
      <polygon points="34,12 526,12 548,34 548,234 526,256 34,256 12,234 12,34" fill="url(#glass)" stroke="{th["frame"]}" stroke-width="5"/>
      <polygon points="34,12 526,12 548,34 548,234 526,256 34,256 12,234 12,34" fill="url(#scan)"/>
      <polygon points="44,24 516,24 536,44 536,224 516,244 44,244 24,224 24,44" fill="none" stroke="rgba(255,255,255,0.45)" stroke-width="2"/>
      <line x1="80" y1="12" x2="180" y2="12" stroke="#FFFFFF" stroke-width="7" stroke-linecap="round"/>
      <line x1="380" y1="256" x2="480" y2="256" stroke="#FFFFFF" stroke-width="7" stroke-linecap="round"/>
      <line x1="12" y1="78" x2="12" y2="190" stroke="{th["frame"]}" stroke-width="9"/>
      <line x1="548" y1="78" x2="548" y2="190" stroke="{th["frame"]}" stroke-width="9"/>
      <polyline points="62,24 18,68" fill="none" stroke="{th["frame"]}" stroke-width="3"/>
      <polyline points="498,24 542,68" fill="none" stroke="{th["frame"]}" stroke-width="3"/>
      <polyline points="62,244 18,200" fill="none" stroke="{th["frame"]}" stroke-width="3"/>
      <polyline points="498,244 542,200" fill="none" stroke="{th["frame"]}" stroke-width="3"/>
    </svg>
    <div class="hud-text">
      <div class="line top" id="l1">{t_esc}</div>
      {f'<div class="line bot" id="l2">{b_esc}</div>' if b_esc else ''}
    </div>
  </div>
</div>
<script>
  function fitLine(el, maxW, minPx) {{
    if (!el) return;
    let sz = parseFloat(getComputedStyle(el).fontSize);
    while (el.scrollWidth > maxW && sz > minPx) {{
      sz -= 2;
      el.style.fontSize = sz + "px";
    }}
  }}
  function fitAll() {{
    fitLine(document.getElementById("l1"), 488, 28);
    fitLine(document.getElementById("l2"), 488, 32);
  }}
  document.fonts.ready.then(fitAll);
  fitAll();
</script>
</body>
</html>"""


def render_hud_thumbnail_playwright(img_path: Path, top_text: str, bot_text: str, out_jpg: Path, theme_name: str = "cyan", badge_text: str = "") -> bool:
    try:
        from playwright.sync_api import sync_playwright
    except Exception as e:
        print(f"[THUMB] Playwright unavailable ({e}) — using full-bleed Pillow HUD fallback.", flush=True)
        return False
    try:
        doc = build_hud_html(img_path, top_text, bot_text, theme_name=theme_name, badge_text=badge_text)
        tmp_png = out_jpg.with_suffix(".hud_tmp.png")
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport={"width": 1280, "height": 720}, device_scale_factor=1)
            page.set_content(doc, wait_until="domcontentloaded", timeout=15000)
            try:
                page.wait_for_load_state("networkidle", timeout=6000)
            except Exception:
                pass
            page.evaluate("() => document.fonts.ready")
            page.wait_for_timeout(180)
            page.screenshot(path=str(tmp_png))
            browser.close()
        Image.open(tmp_png).convert("RGB").save(out_jpg, "JPEG", quality=94, optimize=True)
        tmp_png.unlink(missing_ok=True)
        return True
    except Exception as e:
        print(f"[THUMB] Playwright render failed ({e}) — using full-bleed Pillow HUD fallback.", flush=True)
        return False


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        "C:/Windows/Fonts/impact.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ]
    for c in candidates:
        if Path(c).exists():
            return ImageFont.truetype(c, size)
    return ImageFont.load_default()


def _shot_sort_key(path: Path) -> tuple[int, str]:
    m = re.search(r"(\d+)", path.stem)
    return (int(m.group(1)) if m else 999999, path.name)


def pick_best_image(episode_dir: Path, data: dict) -> Path:
    images_dir = episode_dir / "images"
    for name in ("thumbnail_bg.png", "thumbnail_bg.jpg", "thumbnail_bg.jpeg", "thumbnail_bg.webp"):
        cand = images_dir / name
        if cand.exists() and cand.stat().st_size > 10_000:
            return cand
    for sc in data.get("scenes", []):
        if sc.get("type") == "hero_i2v":
            sid = int(sc["id"])
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                cand = images_dir / f"shot_{sid:02d}{ext}"
                if cand.exists():
                    return cand
    for name in ("shot_01.png", "shot_01.jpg"):
        cand = images_dir / name
        if cand.exists():
            return cand
    all_imgs = sorted(list(images_dir.glob("shot_*.png")) + list(images_dir.glob("shot_*.jpg")), key=_shot_sort_key)
    if all_imgs:
        return all_imgs[0]
    raise FileNotFoundError(f"No shot images found in {images_dir}")


def extract_hook_words(title: str, series_title: str = "") -> list[str]:
    base = re.split(r"\s*[|—–]\s*", title)[0].strip()
    ascii_part = re.sub(r"[^\x20-\x7E]+", " ", base)
    ascii_part = re.sub(r"\s+", " ", ascii_part).strip(" -:|!?.")
    if len(ascii_part) < 4 and series_title:
        ascii_part = re.sub(r"[^\x20-\x7E]+", " ", series_title).strip()
    if len(ascii_part) < 4:
        ascii_part = "SYSTEM AWAKENED"
    return ascii_part.upper().split()[:4]


def split_two_lines(words: list[str]) -> list[str]:
    if len(words) <= 2:
        return [" ".join(words[:1]), " ".join(words[1:])] if len(words) == 2 else [words[0]]
    mid = max(1, len(words) // 2)
    return [" ".join(words[:mid]), " ".join(words[mid:])]


def _render_hud_pillow_fallback(src_img: Path, top_t: str, bot_t: str, out_path: Path, theme_name: str, badge: str) -> None:
    W, H = 1280, 720
    img = Image.open(src_img).convert("RGB")
    src_ratio, dst_ratio = img.width / img.height, W / H
    if src_ratio > dst_ratio:
        new_w = int(img.height * dst_ratio)
        left = int((img.width - new_w) * 0.35)
        img = img.crop((left, 0, left + new_w, img.height))
    else:
        new_h = int(img.width / dst_ratio)
        top = max(0, int((img.height - new_h) * 0.22))
        img = img.crop((0, top, img.width, top + new_h))
    img = ImageEnhance.Sharpness(ImageEnhance.Color(ImageEnhance.Contrast(img.resize((W, H), Image.Resampling.LANCZOS)).enhance(1.18)).enhance(1.22)).enhance(1.20)
    canvas = img.convert("RGBA")

    rgb_map = {"cyan": ((0, 229, 255), (14, 96, 134)), "crimson": ((255, 59, 71), (112, 18, 28)), "gold": ((255, 200, 61), (110, 78, 12))}
    fr_rgb, bg_rgb = rgb_map.get(theme_name, rgb_map["cyan"])

    x0, y0, x1, y1, ch = 686, 420, 1246, 688, 24
    pts = [(x0 + ch, y0), (x1 - ch, y0), (x1, y0 + ch), (x1, y1 - ch), (x1 - ch, y1), (x0 + ch, y1), (x0, y1 - ch), (x0, y0 + ch)]
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(glow).polygon(pts, outline=(*fr_rgb, 210), width=14)
    canvas = Image.alpha_composite(canvas, glow.filter(ImageFilter.GaussianBlur(10)))

    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.polygon(pts, fill=(*bg_rgb, 212), outline=(*fr_rgb, 255), width=6)
    ch2 = ch - 6
    pts2 = [(x0 + 12 + ch2, y0 + 12), (x1 - 12 - ch2, y0 + 12), (x1 - 12, y0 + 12 + ch2), (x1 - 12, y1 - 12 - ch2), (x1 - 12 - ch2, y1 - 12), (x0 + 12 + ch2, y1 - 12), (x0 + 12, y1 - 12 - ch2), (x0 + 12, y0 + 12 + ch2)]
    pd.polygon(pts2, outline=(255, 255, 255, 110), width=2)
    canvas = Image.alpha_composite(canvas, panel)
    d = ImageDraw.Draw(canvas)

    def _fit(txt, max_w, start_sz, sw):
        sz = start_sz
        while sz >= 28:
            f = load_font(sz)
            if d.textbbox((0, 0), txt, font=f, stroke_width=sw)[2] <= max_w:
                return f
            sz -= 4
        return load_font(28)

    if badge:
        fb = load_font(24)
        bb = d.textbbox((0, 0), badge, font=fb)
        bw, bh = bb[2] - bb[0] + 34, bb[3] - bb[1] + 16
        d.polygon([(36, 26), (36 + bw, 26), (26 + bw, 26 + bh), (26, 26 + bh)], fill=(*fr_rgb, 220))
        d.text((48, 32), badge, font=fb, fill=(255, 255, 255, 255))

    ft = _fit(top_t, 490, 62, 7)
    fb2 = _fit(bot_t, 490, 76, 8) if bot_t else ft
    wt = d.textbbox((0, 0), top_t, font=ft, stroke_width=7)[2]
    ht = d.textbbox((0, 0), top_t, font=ft, stroke_width=7)[3]
    cx = (x0 + x1) // 2
    if bot_t:
        wb = d.textbbox((0, 0), bot_t, font=fb2, stroke_width=8)[2]
        hb = d.textbbox((0, 0), bot_t, font=fb2, stroke_width=8)[3]
        yt = (y0 + y1 - (ht + hb + 14)) // 2
        d.text((cx - wt // 2, yt), top_t, font=ft, fill=(255, 212, 40, 255), stroke_width=7, stroke_fill=(8, 14, 22, 255))
        d.text((cx - wb // 2, yt + ht + 14), bot_t, font=fb2, fill=(255, 255, 255, 255), stroke_width=8, stroke_fill=(8, 14, 22, 255))
    else:
        yt = (y0 + y1 - ht) // 2
        d.text((cx - wt // 2, yt), top_t, font=ft, fill=(255, 212, 40, 255), stroke_width=7, stroke_fill=(8, 14, 22, 255))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.convert("RGB").save(out_path, "JPEG", quality=94, optimize=True)


def build_thumbnail(episode_dir: Path, out_path: Path, lang: str = "en", hook_override: str = "") -> Path:
    data = json.loads((episode_dir / "episode.json").read_text(encoding="utf-8"))
    src_img = pick_best_image(episode_dir, data)
    raw_title = hook_override.strip() or data.get("thumbnail_text") or data.get("episode_title") or ""
    words = extract_hook_words(str(raw_title), str(data.get("series_title", "")))
    lines = [ln for ln in split_two_lines(words) if ln]
    top_t = lines[0] if lines else "SYSTEM"
    bot_t = lines[1] if len(lines) > 1 else ""

    part_no = data.get("part_number")
    if data.get("standalone"):
        ep_num = "FULL"
    elif isinstance(part_no, int) or (isinstance(part_no, str) and part_no.isdigit()):
        ep_num = f"PART {int(part_no):02d}"
    else:
        m = re.search(r"ep_?(\d+)", episode_dir.name, flags=re.IGNORECASE)
        ep_num = f"EP {int(m.group(1)):02d}" if (m and int(m.group(1)) < 1000) else "NEW"
    badge = f"{ep_num} • {'HI' if lang == 'hi' else 'EN'}"
    theme_name = pick_hud_theme(f"{data.get('series_title', '')} {raw_title} {' '.join(data.get('tags') or [])}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    used_pw = render_hud_thumbnail_playwright(src_img, top_t, bot_t, out_path, theme_name=theme_name, badge_text=badge)
    if not used_pw:
        _render_hud_pillow_fallback(src_img, top_t, bot_t, out_path, theme_name, badge)
    mode = "Playwright-HUD" if used_pw else "Pillow-HUD"
    print(f"[THUMB] Saved {out_path} ({out_path.stat().st_size // 1024} KB) [{mode}/{theme_name}] from {src_img.name} | hook='{top_t} {bot_t}'", flush=True)
    return out_path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    parser.add_argument("--lang", default="en", choices=["hi", "en"])
    parser.add_argument("--out", required=True)
    parser.add_argument("--hook", default="")
    args = parser.parse_args()
    ep_dir = Path(__file__).resolve().parent.parent / "episodes" / args.episode
    build_thumbnail(ep_dir, Path(args.out), lang=args.lang, hook_override=args.hook)


if __name__ == "__main__":
    main()
