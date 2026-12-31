"""Generate a high-CTR Korean manhwa episode.json (HI + EN) via Gemini with viral tropes, name-free titles, Devanagari TTS text, view-gated sequels, A/B hooks, speakers & moods."""
import argparse
import json
import os
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from google import genai
from google.genai import types

from youtube_extras import pick_best_variant

GENRES = [
    "Infinite Cashback / Billionaire Revenge System",
    "Frozen Apocalypse + Infinite Storage System",
    "Abandoned Heir Returns as Secret Company Owner",
    "Fired Poor Intern Buys Out His Arrogant Boss",
    "Divorced Husband Unlocks 10x Wealth Multiplier System",
    "Underground Auction & Hidden Real Estate Monopoly",
    "Deadly Heatwave + Infinite Luxury Bunker System",
    "Fake-Broke Billionaire Tests Greedy In-Laws",
    "Rebirth Revenge Against a Corrupt Billionaire Family",
    "Debt-Trapped Genius Turns Every Betrayal Into ₹100 Crore",
]
TWISTS = [
    "framed for a ₹500 crore debt and thrown into the rain before awakening a 10x revenge system",
    "laughed out of an elite banquet with only ₹100 before buying the entire hotel on live stream",
    "divorced by his greedy ex-wife right before unlocking an infinite money cashback system",
    "hoarding every ton of food and fuel inside an infinite space before a brutal frozen apocalypse hits",
    "fired by an arrogant billionaire boss who does not realize he secretly bought 51% of the company",
    "locked out by wealthy relatives during a deadly storm while living in a secret fortress bunker",
    "forced to kneel for a loan before exposing the corrupt family's hidden bank collapse",
]
SETTINGS = [
    "Mumbai luxury financial district & glass skyscrapers",
    "snow-buried megacity during a -50C frozen apocalypse",
    "Dubai 5-star hotel & billionaire penthouse",
    "Delhi elite wedding hall & corporate boardroom",
    "luxury private island bunker during global collapse",
    "modern corporate empire headquarters & VIP auction hall",
]

MAX_PARTS_PER_SERIES = 6
MIN_VIEWS_TO_CONTINUE = 500


def load_env(env_path: Path) -> None:
    if not env_path.exists():
        return
    for raw in env_path.read_text(encoding="utf-8").splitlines():
        ln = raw.strip()
        if not ln or ln.startswith("#") or "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        if k.strip() and v.strip() and k.strip() not in os.environ:
            os.environ[k.strip()] = v.strip().strip('"').strip("'")


def load_winning_trends(path: Path) -> dict[str, list[str]]:
    if not path.exists():
        return {"hi": [], "en": []}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        fallback = [str(k).strip() for k in doc.get("winning_keywords", []) if str(k).strip()][:6]
        hi_kw = [str(k).strip() for k in (doc.get("winning_keywords_hi") or fallback) if str(k).strip()][:6]
        en_kw = [str(k).strip() for k in (doc.get("winning_keywords_en") or fallback) if str(k).strip()][:6]
        return {"hi": hi_kw, "en": en_kw}
    except Exception:
        return {"hi": [], "en": []}


def load_past_titles(path: Path) -> list[str]:
    if not path.exists():
        return []
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
        return [str(x).strip() for x in items if str(x).strip()][-30:] if isinstance(items, list) else []
    except Exception:
        return []


def save_past_title(path: Path, title: str) -> None:
    items = load_past_titles(path)
    t = title.strip()
    if t and t.lower() not in {x.lower() for x in items}:
        items.append(t)
    path.write_text(json.dumps(items[-30:], indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _check_part1_views(state: dict) -> int | None:
    """Return max recorded views on the series' latest videos if tokens are available; else None."""
    best = None
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        root = Path(__file__).resolve().parent.parent
        part_videos = state.get("part_videos") or {}
        for lang, tok_name in (("hi", "yt_token_hi.json"), ("en", "yt_token_en.json")):
            tok_path = root / "secrets" / tok_name
            vids = [str(e.get("video_id", "")).strip() for e in (part_videos.get(lang) or []) if e.get("video_id")]
            if not tok_path.exists() or not vids:
                continue
            info = json.loads(tok_path.read_text(encoding="utf-8"))
            creds = Credentials.from_authorized_user_info(info, scopes=info.get("scopes"))
            if not creds.valid and creds.refresh_token:
                creds.refresh(Request())
            yt = build("youtube", "v3", credentials=creds)
            resp = yt.videos().list(part="statistics", id=",".join(vids[:10])).execute()
            for it in resp.get("items", []):
                vc = int(it.get("statistics", {}).get("viewCount", 0))
                best = vc if best is None else max(best, vc)
    except Exception as e:
        print(f"[SERIES] Live view gate check skipped ({e})", flush=True)
    return best


def load_series_state(state_path: Path) -> dict | None:
    if not state_path.exists():
        return None
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if not (state.get("active") and int(state.get("last_part", 0)) < MAX_PARTS_PER_SERIES):
            return None
        # Only continue a series into Part 2+ if it already proved traction (>= MIN_VIEWS_TO_CONTINUE)
        best_views = _check_part1_views(state)
        if best_views is not None and best_views < MIN_VIEWS_TO_CONTINUE:
            print(
                f"[SERIES] Pausing '{state.get('series_title')}' (best views={best_views} < {MIN_VIEWS_TO_CONTINUE}) "
                f"— launching a fresh high-hook Episode 1 instead!",
                flush=True,
            )
            return None
        return state
    except Exception as e:
        print(f"[SERIES] Ignoring unreadable series_state.json: {e}", flush=True)
    return None


def _filter_name_free_variants(variants: list[str], char_descs: dict) -> list[str]:
    """Drop title/hook variants containing invented character names when clean role-based alternatives exist."""
    banned = set()
    for desc in (char_descs or {}).values():
        m = re.match(r"\s*([A-Z][a-z]{2,})", str(desc))
        if m:
            first = m.group(1).lower()
            if first not in {"the", "tall", "young", "cold", "sharp", "rich", "poor", "wealthy", "mysterious", "male", "female"}:
                banned.add(first)
    if not banned:
        return variants
    clean = [v for v in variants if not any(re.search(rf"\b{re.escape(nm)}\b", str(v).lower()) for nm in banned)]
    return clean if clean else variants


def build_auto_idea(prev_state: dict | None) -> tuple[str, str, int, dict | None]:
    if prev_state:
        part_num = int(prev_state.get("last_part", 1)) + 1
        series = prev_state.get("series_title", "Ultimate Tycoon")
        cliff = prev_state.get("last_cliffhanger", "A rival billionaire ambushed the hero.")
        idea = (
            f"DIRECT SEQUEL: Part {part_num} of '{series}'. "
            f"Continue seamlessly from the previous episode's ending cliffhanger: {cliff} "
            f"Keep the EXACT same characters and locked visual descriptions. Raise the stakes with grounded wealth/survival revenge, "
            f"deliver a satisfying counter-move, and end on an even bigger cliffhanger teasing Part {part_num + 1}."
        )
        return series, idea, part_num, prev_state.get("characters")

    rng = random.SystemRandom()
    genre = rng.choice(GENRES)
    twist = rng.choice(TWISTS)
    setting = rng.choice(SETTINGS)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    series = genre.split("/")[0].strip()
    idea = (
        f"Brand-new standalone Episode 1 created on {today} (seed {rng.randint(10000,99999)}). "
        f"Genre: {genre}. Setting: {setting}. Core hook: A relatable underdog protagonist is {twist}. "
        f"Invent fresh grounded character names, believable billionaire/family/survival conflict, and a juicy Ep 1 payoff + cliffhanger."
    )
    return series, idea, 1, None


def build_prompt(episode_id: str, part_num: int, idea: str, series_title: str, locked_chars: dict | None) -> str:
    char_block = ""
    if locked_chars:
        char_block = (
            "\nKEEP THESE EXACT CHARACTER VISUAL DESCRIPTIONS (do not change hair, outfit, eyes, or build):\n"
            + json.dumps(locked_chars, indent=2, ensure_ascii=False)
            + "\n"
        )
    part_tag_rule = (
        "DO NOT put 'Part 1' or 'Ep 1' at the start of the title — make it read like a self-contained viral story!"
        if part_num == 1
        else f"Put 'Ep {part_num}' lightly at the end only (never before the hook)."
    )
    return f"""
You are a viral Hindi & English YouTube manhwa/webtoon story writer (like Bloxy animation: 500 Crore Tha Phir Bhi Bhookha Tha, He Let a Billionaire Control Him... But It Was All His Plan!).
Write a complete, high-retention story ({episode_id}, Part {part_num}) based on this concept:
"{idea}"
{char_block}

STRICT TITLE & STORY RULES (CRITICAL FOR VIEWS):
1. ZERO invented character names in ANY title or thumbnail hook! Never write names like Zian, Voss, Naya, Aarav, Kaelen in titles. Use universal roles instead: "He", "Poor Boy", "Billionaire", "Boss", "Ex-Wife", "Intern", "Husband", "Family".
2. EVERY title MUST include a concrete big number or stark contrast (e.g. "₹500 Crore", "₹100 vs ₹50,000 Cr", "$10 Billion", "51%", "-50°C") + a betrayal/humiliation -> power twist curiosity gap!
3. {part_tag_rule}
4. STRICT NO generic sci-fi / doomsday tropes: NO orbital strikes, NO killer satellites, NO "eradicate humanity", NO AI apocalypse, NO alien viruses, NO "The Architect". Keep drama grounded in visceral **wealth flex, betrayal -> regret, undercover billionaire buyouts, cashback systems, or survival food/bunker hoarding**.
5. Thumbnail hooks MUST be 2-4 punchy uppercase words containing a number or shock contrast (e.g., "₹500 CR SYSTEM!", "BOUGHT 51%!", "BROKE -> ₹1000 CR", "-50°C BUNKER!").

Return STRICT valid JSON only (no markdown fences) with this exact structure:
{{
  "episode_id": "{episode_id}",
  "series_title": "{series_title}",
  "part_number": {part_num},
  "episode_title_hi": "Dramatic Hinglish number+role curiosity title <= 95 chars | Manhwa Hindi",
  "episode_title_en": "Dramatic English number+role curiosity title <= 95 chars | Manhwa",
  "title_variants_hi": ["Variant 1 <= 90 chars (no char names, has big number)", "Variant 2 <= 90 chars", "Variant 3 <= 90 chars"],
  "title_variants_en": ["Variant 1 <= 90 chars (no char names, has big number)", "Variant 2 <= 90 chars", "Variant 3 <= 90 chars"],
  "thumbnail_hooks_hi": ["₹500 CR SYSTEM!", "2-4 WORD SHOCK HOOK"],
  "thumbnail_hooks_en": ["BOUGHT 51%!", "2-4 WORD SHOCK HOOK"],
  "thumbnail_prompt": "16:9 YouTube thumbnail artwork: intense close-up portrait of protagonist positioned on the LEFT third with a cold confident smirk looking sharply at camera, dramatic moody atmospheric background (rain, lightning, luxury skyline, glowing vault or frozen city matching the story) across the RIGHT two-thirds with clean open dark space in the bottom-right corner for a title box, sharp rim lighting, Korean manhwa webtoon cel-shaded style, zero text, no speech bubbles, no watermark",
  "cliffhanger_summary": "1-2 sentence summary of this episode's ending cliffhanger for the next sequel",
  "description_hi": "Short gripping Hinglish description with hashtags",
  "description_en": "Short gripping English description with hashtags",
  "tags": ["manhwa hindi", "system manhwa", "ai manhwa", "webtoon hindi", "manhwa recap", "billionaire revenge"],
  "fps": 30,
  "width": 1920,
  "height": 1080,
  "voice_engine": "indic-parler-tts",
  "bgm_volume": 0.09,
  "sfx_volume": 0.65,
  "style_anchor": "Korean manhwa webtoon illustration style, sharp clean ink lineart, dramatic cinematic cel shading, rich atmospheric lighting, ultra-detailed background, high detail, 16:9 widescreen composition, no text, no speech bubbles, no watermark",
  "characters": {{
    "mc": "Detailed locked visual appearance of the protagonist (age, hair, eyes, outfit, build)",
    "villain": "Detailed locked visual appearance of the main antagonist",
    "ally": "Detailed locked visual appearance of the supporting ally"
  }},
  "scenes": [
    {{
      "id": 1,
      "type": "hero_i2v",
      "speaker": "narrator",
      "mood": "tension",
      "chapter": "Intro",
      "motion": "zoom_in",
      "sfx": "thunder",
      "overlay": null,
      "system_ui": "SYSTEM ACTIVATED",
      "characters": ["mc"],
      "narration": "Rich conversational Hinglish narration beat in Roman script for readable captions (~42-50 words, 2 punchy dramatic sentences).",
      "narration_en": "Matching dramatic English narration beat (~40-48 words, 2 punchy dramatic sentences).",
      "image_prompt": "Rich detailed camera angle + setting + props + lighting + character action, no text",
      "video_prompt": "Short cinematic motion prompt for hero_i2v shots or empty string"
    }}
  ]
}}

Rules:
- Generate EXACTLY 60 to 65 scenes (minimum 15-17 min episode).
- Write 42-50 words for every scene's narration (Roman Hinglish) and 40-48 words for narration_en (English) using vivid, fast-paced storytelling (no filler).
- Mix wide establishing shots, prop close-ups, reaction shots, and 6-8 hero_i2v shots.
- Allowed speaker values: narrator, male_lead, female, villain, ally.
- Allowed mood values: tension, action, reveal, emotional.
- Include short "chapter" titles (2-4 words) on 5-7 major story turning points (null on other scenes).
- Allowed motion values: zoom_in, zoom_out, zoom_in_fast, pan_left, pan_right, shake_zoom.
- Allowed sfx values: thunder, bass_drop, whoosh, system_chime, or null.
- Include 10-14 crisp system_ui short alerts (max 3 short lines separated by \\n).
- Use the exact character keys defined in "characters" inside each scene's "characters" list.
- {"GRAND FINALE: Resolve ALL major plot threads, defeat the main villain completely, and deliver a deeply satisfying conclusion (NO unresolved cliffhanger)." if part_num >= MAX_PARTS_PER_SERIES else f"End on a shocking cliffhanger teasing Part {part_num + 1}."}
""".strip()


def _clean_and_parse_json(raw: str) -> dict:
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
    first, last = txt.find("{"), txt.rfind("}")
    if first != -1 and last > first:
        txt = txt[first : last + 1]
    try:
        return json.loads(txt, strict=False)
    except json.JSONDecodeError:
        # Remove common LLM JSON glitches (trailing commas before } or ])
        repaired = re.sub(r",\s*([}\]])", r"\1", txt)
        return json.loads(repaired, strict=False)


def call_gemini(prompt: str, keys: list[str]) -> dict:
    models = ["gemini-3.8-flash", "gemini-3.5-flash-lite"]
    last_err = ""
    for model in models:
        for k_idx, key in enumerate(keys, start=1):
            client = genai.Client(api_key=key)
            for attempt in range(1, 3):
                try:
                    print(f"[GEN] Trying {model} / key#{k_idx} (attempt {attempt}/2)...", flush=True)
                    resp = client.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.88 if attempt == 1 else 0.72,
                            max_output_tokens=32768,
                        ),
                    )
                    try:
                        return _clean_and_parse_json(resp.text or "")
                    except Exception as pe:
                        fr = ""
                        try:
                            fr = f" finish_reason={resp.candidates[0].finish_reason}"
                        except Exception:
                            pass
                        raise RuntimeError(f"JSON parse failed ({pe}){fr}") from pe
                except Exception as e:
                    last_err = f"{model} key#{k_idx} try#{attempt}: {e}"
                    print(f"  [GEN] Failed: {last_err}", flush=True)
                    if attempt < 2:
                        wait_s = 6 if "503" in str(e) or "429" in str(e) or "UNAVAILABLE" in str(e) else 3
                        time.sleep(wait_s)
    raise RuntimeError(f"All Gemini keys/models failed. Last error: {last_err}")


def _devanagari_ok(text: str) -> bool:
    s = str(text or "").strip()
    dev_chars = len(re.findall(r"[\u0900-\u097F]", s))
    latin_chars = len(re.findall(r"[A-Za-z]", s))
    digits = len(re.findall(r"\d", s))
    return dev_chars >= 15 and latin_chars == 0 and digits == 0


def ensure_devanagari_hi(data: dict, keys: list[str]) -> None:
    """Guarantee every scene has pure spoken Devanagari text for Indic Parler-TTS (no Latin/digits)."""
    scenes = data.get("scenes") or []
    for _pass in range(2):
        missing = [
            {"id": int(s["id"]), "narration": str(s.get("narration", "")).strip()}
            for s in scenes
            if not _devanagari_ok(s.get("narration_hi_dev", ""))
        ]
        if not missing:
            print(f"[TTS-TEXT] All {len(scenes)} scenes have clean Devanagari narration_hi_dev.", flush=True)
            return
        print(f"[TTS-TEXT] Converting {len(missing)} scene(s) to pure spoken Devanagari (pass {_pass + 1}/2)...", flush=True)
        for i in range(0, len(missing), 15):
            chunk = missing[i : i + 15]
            prompt = f"""Convert each Roman Hinglish narration line into pure spoken Devanagari Hindi for a neural TTS model (Indic Parler-TTS).
Rules:
- Preserve exact meaning, pacing, punctuation (। ? ! ,), and dramatic flow.
- Write English loanwords phonetically in Devanagari (e.g., system -> सिस्टम, crore -> करोड़, boss -> बॉस, intern -> इंटर्न, company -> कंपनी, smartphone -> स्मार्टफोन, billion -> बिलियन).
- Spell ALL numbers and symbols as spoken Hindi words (e.g., ₹500 crore -> पांच सौ करोड़ रुपये, 51% -> इक्यावन प्रतिशत, -50°C -> माइनस पचास डिग्री सेल्सियस).
- ZERO Latin letters (A-Z), ZERO digits (0-9), ZERO symbols like ₹, $, %.
Return STRICT JSON ONLY: {{"updates": [{{"id": 1, "narration_hi_dev": "..."}}]}}

SCENES:
{json.dumps(chunk, ensure_ascii=False)}"""
            try:
                res = call_gemini(prompt, keys)
                by_id = {}
                for u in (res.get("updates") or []):
                    if not isinstance(u, dict) or "id" not in u:
                        continue
                    m = re.search(r"\d+", str(u["id"]))
                    if m:
                        by_id[int(m.group(0))] = str(u.get("narration_hi_dev", "")).strip()
                for s in scenes:
                    sid = int(s["id"])
                    if sid in by_id and by_id[sid]:
                        s["narration_hi_dev"] = by_id[sid]
            except Exception as e:
                print(f"[TTS-TEXT] Devanagari batch warning: {e}", flush=True)


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    load_env(root / "config.env")

    parser = argparse.ArgumentParser()
    parser.add_argument("--episode", required=True)
    parser.add_argument("--idea", default="auto", help="Custom idea or 'auto' for view-gated continuation / fresh story")
    args = parser.parse_args()

    keys = [
        k.strip()
        for k in [os.environ.get("GEMINI_API_KEY", ""), os.environ.get("GEMINI_API_KEY_BACKUP", "")]
        if k.strip()
    ]
    if not keys:
        raise SystemExit("Missing GEMINI_API_KEY (and optional GEMINI_API_KEY_BACKUP).")

    state_path = root / "series_state.json"
    past_path = root / "past_titles.json"
    past_titles = load_past_titles(past_path)
    if not args.idea.strip() or args.idea.strip().lower() == "auto":
        prev_state = load_series_state(state_path)
        series_title, idea, part_num, locked_chars = build_auto_idea(prev_state)
        if not prev_state and past_titles:
            idea += " Do NOT repeat or closely copy any of these past titles/themes: " + "; ".join(past_titles[-15:]) + "."
        if not prev_state:
            trends = load_winning_trends(root / "winning_trends.json")
            if (trends["hi"] or trends["en"]) and random.random() < 0.65:
                if trends["en"]:
                    idea += f" English audience data favors themes around: {', '.join(trends['en'][:4])}."
                if trends["hi"]:
                    idea += f" Hindi audience data favors themes/hooks around: {', '.join(trends['hi'][:4])}."
                idea += " Keep Hindi words strictly in Hindi fields and natural English in English fields!"
        print(f"[GEN] Series mode: {series_title} (Part {part_num})", flush=True)
    else:
        series_title, idea, part_num, locked_chars = "Custom Series", args.idea.strip(), 1, None

    data = call_gemini(build_prompt(args.episode, part_num, idea, series_title, locked_chars), keys)

    MIN_SCENES = 60
    MIN_WORDS = 2500

    for expand_round in range(1, 3):
        scenes = data.get("scenes") or []
        if len(scenes) >= MIN_SCENES:
            break
        need = max(10, min(25, 62 - len(scenes)))
        print(f"[GEN] Only {len(scenes)} scenes returned — requesting +{need} continuation scenes (round {expand_round}/2)...", flush=True)
        last_nar = scenes[-1].get("narration_en", "") if scenes else idea
        end_rule = "Resolve the story cleanly in a satisfying grand finale." if part_num >= MAX_PARTS_PER_SERIES else f"End on a shocking cliffhanger teasing Part {part_num + 1}."
        cont_prompt = f"""Continue this Korean manhwa episode seamlessly right after the scene: "{last_nar}".
Series: {data.get('series_title', series_title)} (Part {part_num}).
Characters (keep exact keys): {json.dumps(data.get('characters', {}), ensure_ascii=False)}
Generate EXACTLY {need} MORE high-tension scenes (~42-50 words in narration [Roman Hinglish] and ~40-48 words in narration_en each). {end_rule}
Keep it grounded in wealth revenge, betrayal/regret, or survival hoarding (NO orbital strikes or sci-fi doomsday).
Return STRICT JSON object ONLY: {{"scenes": [ ...same scene schema... ]}}"""
        try:
            extra = call_gemini(cont_prompt, keys)
            extra_scenes = [x for x in (extra.get("scenes") or []) if isinstance(x, dict)] if isinstance(extra, dict) else []
            if extra_scenes:
                scenes.extend(extra_scenes)
                for new_id, sc in enumerate(scenes, start=1):
                    sc["id"] = new_id
                data["scenes"] = scenes
                print(f"[GEN] Expanded episode to {len(scenes)} scenes.", flush=True)
        except Exception as e:
            print(f"[GEN] Continuation batch skipped: {e}", flush=True)
            break

    def _word_counts(sc_list: list[dict]) -> tuple[int, int]:
        wh = sum(len(str(s.get("narration", "")).split()) for s in sc_list)
        we = sum(len(str(s.get("narration_en", "")).split()) for s in sc_list)
        return wh, we

    for enrich_round in range(1, 4):
        scenes = data.get("scenes") or []
        wh, we = _word_counts(scenes)
        if wh >= MIN_WORDS and we >= MIN_WORDS:
            print(f"[GEN] Length target met: {len(scenes)} scenes | HI={wh} words | EN={we} words (~{max(wh, we)/165:.1f} min).", flush=True)
            break
        short_cands = sorted(
            scenes,
            key=lambda s: min(len(str(s.get("narration", "")).split()), len(str(s.get("narration_en", "")).split())),
        )
        batch = [
            {"id": int(s["id"]), "narration": s.get("narration", ""), "narration_en": s.get("narration_en", "")}
            for s in short_cands[:15]
            if min(len(str(s.get("narration", "")).split()), len(str(s.get("narration_en", "")).split())) < 46
        ]
        if not batch:
            print(f"[GEN] Word check stop: HI={wh}, EN={we} (all scenes already >= 46 words).", flush=True)
            break
        print(f"[GEN] Word count HI={wh} / EN={we} (< {MIN_WORDS}) — enriching {len(batch)} short scenes (round {enrich_round}/3)...", flush=True)
        enrich_prompt = f"""Expand each scene's narration (Roman Hinglish) and narration_en (English) to 46-54 crisp, vivid, dramatic words each.
Keep the EXACT same plot beat, tone, speaker perspective, and character names — add sensory tension, stakes, and emotional punch (NO filler).
Return STRICT JSON object ONLY: {{"updates": [{{"id": 1, "narration": "...", "narration_en": "..."}}]}}

SCENES:
{json.dumps(batch, ensure_ascii=False)}"""
        try:
            res = call_gemini(enrich_prompt, keys)
            updates = {}
            for u in (res.get("updates") or []):
                if not isinstance(u, dict) or "id" not in u:
                    continue
                _m_id = re.search(r"\d+", str(u["id"]))
                if _m_id:
                    updates[int(_m_id.group(0))] = u
            changed = 0
            for s in scenes:
                u = updates.get(int(s["id"]))
                if not u:
                    continue
                new_hi = str(u.get("narration", "")).strip()
                new_en = str(u.get("narration_en", "")).strip()
                if len(new_hi.split()) > len(str(s.get("narration", "")).split()):
                    s["narration"] = new_hi
                    s["narration_hi_dev"] = ""
                    changed += 1
                if len(new_en.split()) > len(str(s.get("narration_en", "")).split()):
                    s["narration_en"] = new_en
                    changed += 1
            if not changed:
                break
            wh2, we2 = _word_counts(scenes)
            print(f"[GEN] Enriched narration -> HI={wh2} words | EN={we2} words.", flush=True)
        except Exception as e:
            print(f"[GEN] Narration enrich skipped: {e}", flush=True)
            break

    # Ensure every Hindi scene has clean Devanagari TTS text for Indic Parler-TTS
    ensure_devanagari_hi(data, keys)

    if locked_chars:
        merged = dict(data.get("characters") or {})
        merged.update(locked_chars)
        data["characters"] = merged

    chars_map = data.get("characters", {})
    hi_t_cands = _filter_name_free_variants(data.get("title_variants_hi", []), chars_map)
    en_t_cands = _filter_name_free_variants(data.get("title_variants_en", []), chars_map)
    hi_h_cands = _filter_name_free_variants(data.get("thumbnail_hooks_hi", []), chars_map)
    en_h_cands = _filter_name_free_variants(data.get("thumbnail_hooks_en", []), chars_map)

    hi_title_win, hi_titles_ranked = pick_best_variant(
        hi_t_cands,
        data.get("episode_title_hi", f"{series_title} | Manhwa Hindi"),
    )
    en_title_win, en_titles_ranked = pick_best_variant(
        en_t_cands,
        data.get("episode_title_en", f"{series_title} | Manhwa"),
    )
    hi_hook_win, hi_hooks_ranked = pick_best_variant(hi_h_cands, "₹500 CR SYSTEM!")
    en_hook_win, en_hooks_ranked = pick_best_variant(en_h_cands, "BOUGHT 51%!")
    print(f"[AB] Auto-selected HI title: {hi_title_win}", flush=True)
    print(f"[AB] Auto-selected EN title: {en_title_win}", flush=True)
    print(f"[AB] Auto-selected HI hook: {hi_hook_win} | EN hook: {en_hook_win}", flush=True)

    hi_dir = root / "episodes" / args.episode
    hi_dir.mkdir(parents=True, exist_ok=True)
    hi_data = dict(data)
    for legacy_key in ("voice", "voice_rate", "voice_pitch"):
        hi_data.pop(legacy_key, None)
    hi_data["language"] = "hi"
    hi_data["voice_engine"] = "indic-parler-tts"
    hi_data["episode_title"] = hi_title_win
    hi_data["thumbnail_text"] = hi_hook_win
    (hi_dir / "episode.json").write_text(json.dumps(hi_data, indent=2, ensure_ascii=False), encoding="utf-8")

    en_dir = root / "episodes" / f"{args.episode}_en"
    en_dir.mkdir(parents=True, exist_ok=True)
    en_data = dict(data)
    for legacy_key in ("voice", "voice_rate", "voice_pitch"):
        en_data.pop(legacy_key, None)
    en_data["episode_id"] = f"{args.episode}_en"
    en_data["language"] = "en"
    en_data["voice_engine"] = "kokoro-82m"
    en_data["episode_title"] = en_title_win
    en_data["thumbnail_text"] = en_hook_win
    en_scenes = []
    for sc in data["scenes"]:
        sc_en = dict(sc)
        sc_en["narration"] = sc.get("narration_en", sc["narration"])
        sc_en.pop("narration_hi_dev", None)
        en_scenes.append(sc_en)
    en_data["scenes"] = en_scenes
    (en_dir / "episode.json").write_text(json.dumps(en_data, indent=2, ensure_ascii=False), encoding="utf-8")

    ab_report = {
        "episode_id": args.episode,
        "hi_titles": hi_titles_ranked,
        "en_titles": en_titles_ranked,
        "hi_hooks": hi_hooks_ranked,
        "en_hooks": en_hooks_ranked,
    }
    (hi_dir / "ab_variants.json").write_text(json.dumps(ab_report, indent=2, ensure_ascii=False), encoding="utf-8")

    new_state = {
        "active": part_num < MAX_PARTS_PER_SERIES,
        "series_title": data.get("series_title", series_title),
        "last_episode_id": args.episode,
        "last_part": part_num,
        "last_cliffhanger": data.get("cliffhanger_summary", data["scenes"][-1].get("narration_en", "")),
        "characters": data.get("characters", {}),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    state_path.write_text(json.dumps(new_state, indent=2, ensure_ascii=False), encoding="utf-8")
    save_past_title(past_path, f"{data.get('series_title', series_title)} — {en_title_win}")

    print(f"[GEN] Saved {hi_dir / 'episode.json'}, {en_dir / 'episode.json'} & series_state.json ({len(data['scenes'])} scenes)")


if __name__ == "__main__":
    main()
