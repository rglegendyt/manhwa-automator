"""Generate a high-CTR Korean manhwa episode.json (HI + EN) via Gemini using a 4-act chunked outline, Devanagari TTS text, pause_after pacing, name-free titles & locked characters."""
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

DEFAULT_TARGET_MINUTES = max(10, int(os.environ.get("TARGET_MINUTES", "40") or "40"))
MAX_PARTS_PER_SERIES = int(
    os.environ.get("MAX_PARTS_PER_SERIES", "1" if DEFAULT_TARGET_MINUTES >= 30 else "3") or "1"
)
MIN_VIEWS_TO_CONTINUE = int(os.environ.get("MIN_VIEWS_TO_CONTINUE", "25"))


def compute_length_plan(target_minutes: int) -> dict[str, int]:
    """Scale acts/scenes/word floors dynamically (~4 unique scenes/min = ~15s/scene, zero visual degradation)."""
    mins = max(10, int(target_minutes))
    if mins <= 18:
        num_acts = 4
    elif mins <= 28:
        num_acts = 6
    elif mins <= 45:
        num_acts = 8
    else:
        num_acts = 10
    target_scenes = max(num_acts * 3, int(round(mins * 4.0)))
    scenes_per_act = max(3, int(round(target_scenes / num_acts)))
    total_scenes = num_acts * scenes_per_act
    return {
        "target_minutes": mins,
        "num_acts": num_acts,
        "scenes_per_act": scenes_per_act,
        "total_scenes": total_scenes,
        "min_scenes": max(4, total_scenes - 4),
        "min_words": max(160, int(round(total_scenes * 38.0))),
    }


LENGTH_PLAN = compute_length_plan(DEFAULT_TARGET_MINUTES)
NUM_ACTS = LENGTH_PLAN["num_acts"]
SCENES_PER_ACT = LENGTH_PLAN["scenes_per_act"]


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
        # Never leak Hindi Shorts keywords into English titles or vice versa!
        hi_kw = [str(k).strip() for k in (doc.get("winning_keywords_hi") or []) if str(k).strip()][:4]
        en_kw = [str(k).strip() for k in (doc.get("winning_keywords_en") or []) if str(k).strip()][:4]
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


def _build_default_act_outline(num_acts: int) -> list[dict]:
    if num_acts == 8:
        templates = [
            (1, "Hook & Public Humiliation", ["Cold-open humiliation & stakes", "Protagonist endures mockery", "Antagonist flexes power", "Public ultimatum", "First ominous clue"]),
            (2, "Awakening & First Counter-Move", ["Rock-bottom turning point", "System/hidden leverage unlocks", "Quiet test of power", "First rival miscalculates", "Decision to strike back"]),
            (3, "First Flex & Early Shock", ["Enters elite arena", "Rivals laugh off protagonist", "Bold high-stakes move", "First jaw-dropping reveal", "Crowd whispers shift"]),
            (4, "Betrayal & Escalation", ["Trusted ally or family turns cold", "Villain uncovers weakness", "Stakes double with public trap", "Protagonist plays along quietly", "Midpoint twist cliffhanger"]),
            (5, "Counter-Trap & Darkest Hour", ["Villain executes dirty scheme", "Media/board turns hostile", "False defeat moment", "Hidden ledger or call unlocked", "Silent promise of reckoning"]),
            (6, "Hidden Ally & Evidence Strike", ["Key ally arrives with proof", "Behind-the-scenes buyout/move", "Subordinate defects from villain", "Villain grows desperate", "Night before final showdown"]),
            (7, "Climax Showdown", ["Confrontation before full crowd", "Villain plays final trump card", "Evidence & ownership revealed", "Shockwave reactions", "Empire crumbles in real time"]),
            (8, "Total Reckoning & Payoff", ["Villain begs for mercy", "Final poetic karma verdict", "Ally & innocent vindicated", "Protagonist takes throne", "Emotional closing payoff"]),
        ]
    elif num_acts == 6:
        templates = [
            (1, "Hook & Humiliation", ["Opening betrayal", "Public mockery", "Low point"]),
            (2, "Awakening & First Flex", ["Leverage activates", "First quiet victory"]),
            (3, "Rising Stakes", ["Rivals unite", "Trap laid"]),
            (4, "Darkest Hour", ["False defeat", "Secret proof found"]),
            (5, "Climax Showdown", ["Public reveal", "Villain collapses"]),
            (6, "Payoff & Closure", ["Poetic justice", "Final resolution"]),
        ]
    else:
        templates = [
            (1, "Hook & Humiliation", ["Beat 1...", "Beat 2...", "Beat 3...", "Beat 4...", "Beat 5..."]),
            (2, "System Awakening & First Flex", ["Beat 1...", "Beat 2...", "Beat 3...", "Beat 4...", "Beat 5..."]),
            (3, "Villain Counter-Trap & Escalation", ["Beat 1...", "Beat 2...", "Beat 3...", "Beat 4...", "Beat 5..."]),
            (4, "Climax Payoff & Resolution", ["Beat 1...", "Beat 2...", "Beat 3...", "Beat 4...", "Beat 5..."]),
        ]
    return [{"act": a, "title": t, "beats": b} for a, t, b in templates[:num_acts]]


def build_blueprint_prompt(episode_id: str, part_num: int, idea: str, series_title: str, locked_chars: dict | None, plan: dict[str, int] | None = None) -> str:
    lp = plan or LENGTH_PLAN
    num_acts = lp["num_acts"]
    char_block = ""
    if locked_chars:
        char_block = (
            "\nKEEP THESE EXACT CHARACTER VISUAL DESCRIPTIONS (do not change hair, outfit, eyes, or build):\n"
            + json.dumps(locked_chars, indent=2, ensure_ascii=False)
            + "\n"
        )
    part_tag_rule = (
        "DO NOT put 'Part 1' or 'Ep 1' at the start of the title — make it read like a self-contained viral full story!"
        if part_num == 1
        else f"Put 'Ep {part_num}' lightly at the end only (never before the hook)."
    )
    if MAX_PARTS_PER_SERIES <= 1:
        finale_note = (
            f"STANDALONE COMPLETE ~{lp['target_minutes']}-MINUTE MOVIE: Resolve ALL major plot threads in Act {num_acts} "
            "with total victory, poetic karma, and emotional closure (NO unresolved cliffhanger!)."
        )
    elif part_num >= MAX_PARTS_PER_SERIES:
        finale_note = (
            f"GRAND FINALE: Resolve ALL major plot threads in Act {num_acts} with total victory and emotional closure "
            "(NO unresolved cliffhanger)."
        )
    else:
        finale_note = (
            f"Act {num_acts} MUST deliver a huge Episode {part_num} payoff AND end on a shocking cliffhanger teasing Part {part_num + 1}."
        )
    outline_json = json.dumps(_build_default_act_outline(num_acts), indent=2, ensure_ascii=False)
    return f"""You are a viral Hindi & English YouTube manhwa/webtoon story architect (like Bloxy animation).
Design the story blueprint and {num_acts}-act outline for {episode_id} (Part {part_num}, target ~{lp['target_minutes']} min across {lp['total_scenes']} scenes) based on:
"{idea}"
{char_block}

STRICT TITLE & STORY RULES (CRITICAL FOR VIEWS):
1. ZERO invented character names in ANY title or thumbnail hook! Use universal roles: "He", "Poor Boy", "Billionaire", "Boss", "Ex-Wife", "Intern", "Husband", "Family".
2. EVERY title MUST include a concrete big number or stark contrast (e.g. "₹500 Crore", "₹100 vs ₹50,000 Cr", "$10 Billion", "51%", "-50°C") + betrayal/humiliation -> power twist curiosity gap!
3. {part_tag_rule}
4. NO generic sci-fi/doomsday tropes (NO orbital strikes, killer satellites, "eradicate humanity", AI apocalypse, alien viruses, "The Architect"). Keep drama grounded in visceral wealth flex, betrayal -> regret, undercover buyouts, cashback systems, or survival hoarding.
5. Make every act earn its runtime with real twists, reversals, secondary characters, and escalating stakes — ZERO filler or repetitive scenes!
6. Thumbnail hooks MUST be 2-4 uppercase words with a number or shock contrast (e.g. "₹500 CR SYSTEM!", "BOUGHT 51%!", "-50°C BUNKER!").
7. {finale_note}

Return STRICT valid JSON only (no markdown fences):
{{
  "episode_id": "{episode_id}",
  "series_title": "{series_title}",
  "part_number": {part_num},
  "episode_title_hi": "Dramatic Hinglish number+role curiosity title <= 95 chars | Manhwa Hindi",
  "episode_title_en": "Dramatic English number+role curiosity title <= 95 chars | Manhwa",
  "title_variants_hi": ["Variant 1 <= 90 chars", "Variant 2 <= 90 chars", "Variant 3 <= 90 chars"],
  "title_variants_en": ["Variant 1 <= 90 chars", "Variant 2 <= 90 chars", "Variant 3 <= 90 chars"],
  "thumbnail_hooks_hi": ["₹500 CR SYSTEM!", "2-4 WORD SHOCK HOOK"],
  "thumbnail_hooks_en": ["BOUGHT 51%!", "2-4 WORD SHOCK HOOK"],
  "thumbnail_prompt": "2boys, confrontation framing, left side intense close-up portrait of protagonist with calm smirk, right side shocked arrogant rival, luxury glass boardroom background, dark open bottom-right corner, sharp rim lighting, Korean manhwa cel-shaded style, zero text, no speech bubbles",
  "thumbnail_chars": ["mc", "villain"],
  "cliffhanger_summary": "1-2 sentence summary of the ending payoff or cliffhanger",
  "description_hi": "Short gripping Hinglish description with hashtags",
  "description_en": "Short gripping English description with hashtags",
  "tags": ["manhwa hindi", "system manhwa", "ai manhwa", "webtoon hindi", "manhwa recap", "billionaire revenge"],
  "characters": {{
    "mc": "SHORT DANBOORU TAGS ONLY (NO name, NO age in parens, NO tiger/holographic/encrypted): e.g. 1boy, athletic build, messy black hair, golden eyes, white dress shirt, rolled-up sleeves, black wristwatch",
    "villain": "SHORT DANBOORU TAGS ONLY (NO name, NO age in parens, NO animal pins): e.g. 1boy, broad shoulders, slicked-back dark hair, smirk, grey eyes, charcoal suit, dark tie, small gold lapel pin",
    "ally": "SHORT DANBOORU TAGS ONLY (NO name, NO age in parens, NO encrypted/sci-fi words): e.g. 1girl, chestnut hair, high ponytail, green eyes, gold-rimmed glasses, navy blazer, white blouse"
  }},
  "act_outline": {outline_json}
}}""".strip()


def build_act_prompt(
    act_num: int,
    total_acts: int,
    start_id: int,
    count: int,
    blueprint: dict,
    act_info: dict,
    prev_tail: list[dict],
    part_num: int,
) -> str:
    prev_ctx = ""
    if prev_tail:
        slim = [
            {
                "id": s.get("id"),
                "speaker": s.get("speaker"),
                "narration": s.get("narration"),
                "narration_en": s.get("narration_en"),
            }
            for s in prev_tail
        ]
        prev_ctx = "\nCONTINUE SEAMLESSLY RIGHT AFTER THESE PREVIOUS SCENES:\n" + json.dumps(slim, ensure_ascii=False) + "\n"

    end_rule = (
        f"End Act {act_num} cleanly with total victory, poetic justice, and emotional closure (no unresolved cliffhanger)."
        if act_num == total_acts and part_num >= MAX_PARTS_PER_SERIES
        else (
            f"End Act {act_num} on a jaw-dropping cliffhanger teasing Part {part_num + 1}: {blueprint.get('cliffhanger_summary', '')}"
            if act_num == total_acts
            else f"End Act {act_num} on a sharp mini-cliffhanger pulling directly into Act {act_num + 1}."
        )
    )
    return f"""You are writing ACT {act_num} of {total_acts} for a viral Korean manhwa YouTube episode (scenes {start_id} to {start_id + count - 1}).
Series: {blueprint.get('series_title')} (Part {part_num})
Act {act_num} Goal: {act_info.get('title', f'Act {act_num}')}
Beats to dramatize in rich vivid detail:
{json.dumps(act_info.get('beats', []), indent=2, ensure_ascii=False)}
Characters (use EXACT keys in each scene's "characters" list):
{json.dumps(blueprint.get('characters', {}), indent=2, ensure_ascii=False)}
{prev_ctx}
QUALITY & PACING RULES:
- Write EXACTLY {count} vivid, high-tension scenes (IDs {start_id} through {start_id + count - 1}). Do NOT rush, summarize, or repeat earlier beats!
- Every scene MUST have 39-46 words in "narration" (punchy conversational Roman Hinglish) AND 39-46 words in "narration_en" (matching dramatic English).
- ALSO include "narration_hi_dev": the EXACT same Hindi narration written in PURE spoken Devanagari script (phonetic Devanagari for English loanwords like सिस्टम/करोड़/बॉस/कंपनी; spell ALL numbers/symbols as spoken Hindi words; ZERO Latin A-Z letters, ZERO digits 0-9, ZERO ₹/$/% symbols!).
- Vary camera angles (extreme close-up eyes, low-angle power shot, wide luxury hall, reaction shot, prop detail). Make 2 scenes per act "hero_i2v" with cinematic "video_prompt".
- IMAGE_PROMPT FORMAT (CRITICAL FOR SDXL): write 16-30 concise comma-separated **Danbooru visual tags** — NOT sentences!
  * ALWAYS start with the exact subject count: "1boy, solo", "1girl, solo", "2boys", "1boy, 1girl", or "no humans" (for empty environments/props).
  * NEVER write proper character names (no Devraj/Vikram/Kavya), brackets [], colons :, semicolons ;, or ages in parens.
  * NEVER write metaphorical animals ("gold tiger pin"), sci-fi armor/weapons ("holographic", "encrypted", "gun", "laser", "robot", "cyberpunk"), or multi-panel/collage words in grounded corporate/family drama.
  * For 2-character shots, put positions clearly (e.g., "1boy, 1girl, woman on left, man on right, tense confrontation, luxury boardroom").
- Allowed speaker values: narrator, male_lead, female, villain, ally.
- Allowed mood values: tension, action, reveal, emotional.
- Allowed motion values: zoom_in, zoom_out, zoom_in_fast, pan_left, pan_right, shake_zoom.
- Allowed sfx values: thunder, bass_drop, whoosh, system_chime, or null.
- Include 2-3 crisp "system_ui" short alerts per act (max 3 short lines separated by \\n; null on other scenes).
- Put EXACTLY 1 crisp "chapter" label (2-4 words, e.g., "{act_info.get('title', f'Act {act_num}')[:28]}") on the FIRST scene of this act (id={start_id}); null on other scenes.
- Include "pause_after" in seconds for dramatic rhythm (0.15 rapid action, 0.22-0.30 normal beat, 0.50-0.65 silence after major twist/reveal/cliffhanger). Do NOT invent timestamps.
- {end_rule}

Return STRICT JSON ONLY (no markdown fences):
{{
  "scenes": [
    {{
      "id": {start_id},
      "type": "hero_i2v",
      "speaker": "narrator",
      "mood": "tension",
      "chapter": "Intro",
      "motion": "zoom_in",
      "sfx": "thunder",
      "overlay": null,
      "system_ui": "SYSTEM ACTIVATED",
      "pause_after": 0.35,
      "characters": ["mc"],
      "narration": "Rich conversational Hinglish narration beat in Roman script (~39-46 words).",
      "narration_hi_dev": "वही कहानी शुद्ध देवनागरी लिपि में, बिना किसी अंग्रेज़ी अक्षर या अंक के।",
      "narration_en": "Matching dramatic English narration beat (~39-46 words).",
      "image_prompt": "1boy, solo, low angle, dramatic lighting, rainy glass boardroom, holding black folder, tense expression, detailed interior",
      "video_prompt": "Short cinematic motion prompt for hero_i2v shots or empty string"
    }}
  ]
}}""".strip()


def _clean_and_parse_json(raw: str) -> dict:
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", (raw or "").strip(), flags=re.IGNORECASE)
    first, last = txt.find("{"), txt.rfind("}")
    if first != -1 and last > first:
        txt = txt[first : last + 1]
    try:
        return json.loads(txt, strict=False)
    except json.JSONDecodeError:
        repaired = re.sub(r",\s*([}\]])", r"\1", txt)
        return json.loads(repaired, strict=False)


_DEAD_QUOTA: set[tuple[str, int]] = set()
_DEAD_MODELS: set[str] = set()


def _get_script_models() -> list[str]:
    env_m = os.environ.get("GEMINI_SCRIPT_MODELS", "").strip()
    if env_m:
        parsed = [m.strip() for m in env_m.split(",") if m.strip()]
        if parsed:
            return parsed
    return ["gemini-3.8-flash", "gemini-4-hydrogen", "gemini-3.6-flash", "gemini-3.5-flash-lite"]


def call_gemini(prompt: str, keys: list[str], max_output_tokens: int = 16384) -> dict:
    import random

    models = [m for m in _get_script_models() if m not in _DEAD_MODELS]
    last_err = ""
    for model in models:
        if model in _DEAD_MODELS:
            continue
        for round_idx in range(1, 3):
            for k_idx, key in enumerate(keys, start=1):
                if (model, k_idx) in _DEAD_QUOTA or model in _DEAD_MODELS:
                    continue
                client = genai.Client(api_key=key)
                try:
                    print(f"[GEN] Trying {model} / key#{k_idx} (round {round_idx}/2)...", flush=True)
                    resp = client.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json",
                            temperature=0.86 if round_idx == 1 else 0.70,
                            max_output_tokens=max_output_tokens,
                        ),
                    )
                    fr_val = ""
                    try:
                        fr_val = str(resp.candidates[0].finish_reason)
                    except Exception:
                        pass
                    if "MAX_TOKENS" in fr_val:
                        raise RuntimeError(f"Truncated output (finish_reason={fr_val})")
                    try:
                        return _clean_and_parse_json(resp.text or "")
                    except Exception as pe:
                        raise RuntimeError(f"JSON parse failed ({pe}) finish_reason={fr_val}") from pe
                except Exception as e:
                    err_s = str(e)
                    last_err = f"{model} key#{k_idx} r#{round_idx}: {err_s}"
                    print(f"  [GEN] Failed: {last_err}", flush=True)
                    if "404" in err_s or "NOT_FOUND" in err_s:
                        print(f"  [GEN] Dropping unavailable model {model} (404) for rest of run.", flush=True)
                        _DEAD_MODELS.add(model)
                        break
                    if "429" in err_s and ("PerDay" in err_s or "limit: 20" in err_s or "RESOURCE_EXHAUSTED" in err_s and "day" in err_s.lower()):
                        print(f"  [GEN] Marking {model}/key#{k_idx} daily quota exhausted — rotating immediately.", flush=True)
                        _DEAD_QUOTA.add((model, k_idx))
                        continue
                    wait_s = (4.0 * round_idx + random.uniform(0.5, 2.0)) if any(c in err_s for c in ("503", "429", "UNAVAILABLE")) else 2.5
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
        for i in range(0, len(missing), 16):
            chunk = missing[i : i + 16]
            prompt = f"""Convert each Roman Hinglish narration line into pure spoken Devanagari Hindi for a neural TTS model (Indic Parler-TTS).
Rules:
- Preserve exact meaning, pacing, sentence count, punctuation (। ? ! ,), and dramatic flow.
- Write English loanwords phonetically in Devanagari (e.g., system -> सिस्टम, crore -> करोड़, boss -> बॉस, intern -> इंटर्न, company -> कंपनी, smartphone -> स्मार्टफोन, billion -> बिलियन).
- Spell ALL numbers and symbols as spoken Hindi words (e.g., ₹500 crore -> पांच सौ करोड़ रुपये, 51% -> इक्यावन प्रतिशत, -50°C -> माइनस पचास डिग्री सेल्सियस).
- ZERO Latin letters (A-Z), ZERO digits (0-9), ZERO symbols like ₹, $, %.
Return STRICT JSON ONLY: {{"updates": [{{"id": 1, "narration_hi_dev": "..."}}]}}

SCENES:
{json.dumps(chunk, ensure_ascii=False)}"""
            try:
                res = call_gemini(prompt, keys, max_output_tokens=16384)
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


def _normalize_pause(val) -> float:
    try:
        return round(max(0.12, min(0.85, float(val))), 2)
    except Exception:
        return 0.22


_APOC_RE = re.compile(r"\b(frozen apocalypse|deadly heatwave|bunker|snow-buried|zombie|post-apocalyptic|wasteland)\b", re.I)
_FEM_RE = re.compile(r"\b(1girl|woman|female|lady|ponytail|dress(?!\s+shirt)|pant-?suit|stiletto|skirt|blouse)\b", re.I)
_SUBJ_RE = re.compile(r"\b(no humans|1boy|1girl|2boys|2girls|3boys|3girls|crowd)\b", re.I)
_POISON_FIXES = [
    (re.compile(r"\bgold(?:en)?\s+tiger\s+(?:lapel\s+)?pin\b", re.I), "small gold lapel pin"),
    (re.compile(r"\btiger\s+(?:lapel\s+)?pin\b", re.I), "small gold lapel pin"),
    (re.compile(r"\bglowing\s+holographic\s+system\s+wrist\s+interface\b", re.I), "black wristwatch"),
    (re.compile(r"\bholographic\s+system\s+wrist\s+interface\b", re.I), "black wristwatch"),
    (re.compile(r"\bholographic\s+interface\b", re.I), "blue digital screen"),
    (re.compile(r"\bholographic\b", re.I), "glowing blue"),
    (re.compile(r"\bexecutive\s+encrypted\s+ledger\s+tablet\b", re.I), "black tablet"),
    (re.compile(r"\bencrypted\s+ledger\s+tablet\b", re.I), "black tablet"),
    (re.compile(r"\bencrypted\s+", re.I), ""),
]


def _clean_tag_str(raw: str, banned_names: list[str], grounded: bool) -> str:
    s = re.sub(r"\[CHARACTER LOCK:[^\]]*\]", " ", str(raw or ""), flags=re.I)
    s = re.sub(r"^\s*[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2}\s*(?:\(\d{1,3}\))?\s*:\s*", "", s)
    s = re.sub(r"\(\s*\d{1,3}\s*\)", " ", s)
    s = re.sub(r"[\[\]{}]", " ", s)
    s = re.sub(r"[:;]", ", ", s)
    for nm in banned_names:
        s = re.sub(rf"\b{re.escape(nm)}\b", " ", s, flags=re.I)
    if grounded:
        for pat, repl in _POISON_FIXES:
            s = pat.sub(repl, s)
    s = re.sub(r"\s*,\s*,+", ", ", re.sub(r"\s+", " ", s))
    out, seen = [], set()
    for p in s.split(","):
        tok = p.strip(" .")
        k = tok.lower()
        if tok and k not in seen:
            seen.add(k)
            out.append(tok)
    return ", ".join(out)


def sanitize_visual_fields(data: dict) -> None:
    """Ensure characters, image_prompt, and thumbnail_prompt are clean Danbooru tags with subject counts."""
    blob = f"{data.get('series_title', '')} {data.get('episode_title_en', '')} {data.get('cliffhanger_summary', '')}"
    grounded = not bool(_APOC_RE.search(blob))
    data["visual_mode"] = "grounded_drama" if grounded else "survival_apocalypse"
    raw_chars = data.get("characters") or {}
    banned: list[str] = []
    for desc in raw_chars.values():
        m = re.match(r"^\s*([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\s*(?:\(\d{1,3}\))?\s*:", str(desc or ""))
        if m:
            for tok in m.group(1).split():
                if len(tok) >= 3 and tok.lower() not in {"the", "tall", "lean", "young", "cold", "sharp", "dark", "boy", "girl", "man", "woman"}:
                    banned.append(tok)
    banned = sorted(set(banned), key=len, reverse=True)
    clean_chars = {k: _clean_tag_str(v, banned, grounded) for k, v in raw_chars.items()}
    data["characters"] = clean_chars

    def _with_count(tags: str, ckeys: list[str]) -> str:
        low = tags.lower()
        if "no humans" in low:
            return tags
        valid = [c for c in ckeys if c in clean_chars]
        if len(valid) == 1:
            if _SUBJ_RE.search(low):
                return tags
            pref = "1girl, solo" if _FEM_RE.search(clean_chars[valid[0]]) else "1boy, solo"
            return f"{pref}, {tags}" if tags else pref
        if len(valid) >= 2:
            nf = sum(1 for k in valid[:2] if _FEM_RE.search(clean_chars[k]))
            pref = "2girls" if nf == 2 else ("1boy, 1girl" if nf == 1 else "2boys")
            t = re.sub(r"\b(solo|2boys|2girls|1boy,\s*1girl|1girl,\s*1boy|1boy|1girl)\s*,?\s*", "", tags, flags=re.I).strip(" ,")
            return f"{pref}, {t}" if t else pref
        return tags

    for sc in data.get("scenes") or []:
        raw_p = _clean_tag_str(sc.get("image_prompt", ""), banned, grounded)
        sc["image_prompt"] = _with_count(raw_p, list(sc.get("characters") or []))

    if data.get("thumbnail_prompt"):
        t_chars = [c for c in (data.get("thumbnail_chars") or ["mc", "villain"]) if c in clean_chars][:2]
        data["thumbnail_chars"] = t_chars
        tp = _clean_tag_str(data["thumbnail_prompt"], banned, grounded)
        data["thumbnail_prompt"] = _with_count(tp, t_chars)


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
            if (trends["hi"] or trends["en"]) and random.random() < 0.40:
                if trends["en"]:
                    idea += f" Optional light English theme inspiration (only if natural; do NOT stuff keywords into titles): {', '.join(trends['en'])}."
                if trends["hi"]:
                    idea += f" Optional light Hindi theme inspiration (only if natural; do NOT stuff keywords into titles): {', '.join(trends['hi'])}."
                idea += " Keep Hindi words strictly in Hindi fields and natural English in English fields!"
        print(f"[GEN] Series mode: {series_title} (Part {part_num})", flush=True)
    else:
        series_title, idea, part_num, locked_chars = "Custom Series", args.idea.strip(), 1, None

    # 1. Blueprint call (compact JSON: metadata, characters, titles, hooks, multi-act outline)
    total_steps = NUM_ACTS + 1
    print(
        f"[GEN] Step 1/{total_steps}: Generating story blueprint & {NUM_ACTS}-act outline "
        f"(target ~{LENGTH_PLAN['target_minutes']} min, {LENGTH_PLAN['total_scenes']} scenes, max_parts={MAX_PARTS_PER_SERIES})...",
        flush=True,
    )
    blueprint = call_gemini(
        build_blueprint_prompt(args.episode, part_num, idea, series_title, locked_chars, plan=LENGTH_PLAN),
        keys,
        max_output_tokens=8192,
    )
    if locked_chars:
        merged = dict(blueprint.get("characters") or {})
        merged.update(locked_chars)
        blueprint["characters"] = merged

    outline = blueprint.get("act_outline") if isinstance(blueprint.get("act_outline"), list) else []
    default_outline = _build_default_act_outline(NUM_ACTS)
    while len(outline) < NUM_ACTS:
        n = len(outline) + 1
        fallback_item = default_outline[n - 1] if n - 1 < len(default_outline) else {"act": n, "title": f"Act {n}", "beats": [f"Escalate the conflict and stakes for act {n}."]}
        outline.append(fallback_item)

    # 2. Generate NUM_ACTS x SCENES_PER_ACT scenes (inline Devanagari saves ~18+ Gemini calls!)
    all_scenes: list[dict] = []
    min_accept = max(8, int(SCENES_PER_ACT * 0.70))
    for act_idx in range(1, NUM_ACTS + 1):
        act_info = outline[act_idx - 1]
        start_id = len(all_scenes) + 1
        print(f"[GEN] Step {act_idx + 1}/{total_steps}: Generating Act {act_idx}/{NUM_ACTS} ({act_info.get('title', '')}, {SCENES_PER_ACT} scenes)...", flush=True)
        act_scenes: list[dict] = []
        for act_try in range(1, 3):
            resp = call_gemini(
                build_act_prompt(
                    act_idx, NUM_ACTS, start_id, SCENES_PER_ACT,
                    blueprint, act_info, all_scenes[-2:], part_num,
                ),
                keys,
                max_output_tokens=16384,
            )
            cand = [x for x in (resp.get("scenes") or []) if isinstance(x, dict)] if isinstance(resp, dict) else []
            if len(cand) >= min_accept:
                act_scenes = cand
                break
            print(f"  [GEN] Act {act_idx} returned only {len(cand)} scenes (try {act_try}/2), retrying...", flush=True)
            if cand and len(cand) > len(act_scenes):
                act_scenes = cand
        if not act_scenes:
            raise RuntimeError(f"Act {act_idx} failed to generate scenes.")
        # Guarantee each act opens with a clean chapter marker for YouTube chapters
        if not str(act_scenes[0].get("chapter") or "").strip():
            act_scenes[0]["chapter"] = str(act_info.get("title") or f"Act {act_idx}")[:32]
        all_scenes.extend(act_scenes)
        print(f"  [GEN] Act {act_idx} done: +{len(act_scenes)} scenes (total={len(all_scenes)})", flush=True)

    for idx, sc in enumerate(all_scenes, start=1):
        sc["id"] = idx
        sc["pause_after"] = _normalize_pause(sc.get("pause_after", 0.22))

    data = dict(blueprint)
    data.pop("act_outline", None)
    data["fps"] = 30
    data["width"] = 1920
    data["height"] = 1080
    data["bgm_volume"] = 0.09
    data["sfx_volume"] = 0.65
    data["target_minutes"] = LENGTH_PLAN["target_minutes"]
    data["standalone"] = MAX_PARTS_PER_SERIES <= 1
    data["style_anchor"] = (
        "Korean manhwa webtoon illustration style, sharp clean ink lineart, dramatic cinematic cel shading, "
        "rich atmospheric lighting, ultra-detailed background, high detail, 16:9 widescreen composition, no text, no speech bubbles, no watermark"
    )
    data["scenes"] = all_scenes

    # Safety top-up if total came out under target floor (keeps ~4 scenes/min pacing intact!)
    MIN_SCENES = LENGTH_PLAN["min_scenes"]
    MIN_WORDS = LENGTH_PLAN["min_words"]
    target_total = LENGTH_PLAN["total_scenes"]
    if len(data["scenes"]) < MIN_SCENES:
        need_total = target_total - len(data["scenes"])
        while need_total > 0:
            batch_need = min(20, need_total)
            print(f"[GEN] Only {len(data['scenes'])} scenes (< {MIN_SCENES}) — requesting +{batch_need} continuation scenes...", flush=True)
            last_nar = data["scenes"][-1].get("narration_en", "")
            cont_prompt = f"""Continue this Korean manhwa episode seamlessly right after: "{last_nar}".
Characters: {json.dumps(data.get('characters', {}), ensure_ascii=False)}
Generate EXACTLY {batch_need} MORE high-tension scenes (~39-46 words in narration [Roman Hinglish], pure Devanagari narration_hi_dev with ZERO Latin/digits/symbols, ~39-46 words in narration_en, plus pause_after).
Return STRICT JSON ONLY: {{"scenes": [ ...same scene schema... ]}}"""
            try:
                extra = call_gemini(cont_prompt, keys, max_output_tokens=16384)
                ex = [x for x in (extra.get("scenes") or []) if isinstance(x, dict)] if isinstance(extra, dict) else []
                if not ex:
                    break
                data["scenes"].extend(ex)
                for idx, sc in enumerate(data["scenes"], start=1):
                    sc["id"] = idx
                    sc["pause_after"] = _normalize_pause(sc.get("pause_after", 0.22))
                need_total -= len(ex)
            except Exception as e:
                print(f"[GEN] Continuation top-up skipped: {e}", flush=True)
                break

    def _word_counts(sc_list: list[dict]) -> tuple[int, int]:
        wh = sum(len(str(s.get("narration", "")).split()) for s in sc_list)
        we = sum(len(str(s.get("narration_en", "")).split()) for s in sc_list)
        return wh, we

    for enrich_round in range(1, 4):
        scenes = data["scenes"]
        wh, we = _word_counts(scenes)
        if wh >= MIN_WORDS and we >= MIN_WORDS:
            print(f"[GEN] Length target met: {len(scenes)} scenes | HI={wh} words | EN={we} words (~{max(wh, we)/160:.1f} min).", flush=True)
            break
        short_cands = sorted(
            scenes,
            key=lambda s: min(len(str(s.get("narration", "")).split()), len(str(s.get("narration_en", "")).split())),
        )
        batch = [
            {"id": int(s["id"]), "narration": s.get("narration", ""), "narration_en": s.get("narration_en", "")}
            for s in short_cands[:20]
            if min(len(str(s.get("narration", "")).split()), len(str(s.get("narration_en", "")).split())) < 42
        ]
        if not batch:
            break
        print(f"[GEN] Word count HI={wh} / EN={we} (< {MIN_WORDS}) — enriching {len(batch)} short scenes (round {enrich_round}/3)...", flush=True)
        enrich_prompt = f"""Expand each scene's narration (Roman Hinglish) and narration_en (English) to 44-50 crisp, vivid, dramatic words each.
Keep exact same plot beat, tone, and character names. Return STRICT JSON ONLY: {{"updates": [{{"id": 1, "narration": "...", "narration_en": "..."}}]}}

SCENES:
{json.dumps(batch, ensure_ascii=False)}"""
        try:
            res = call_gemini(enrich_prompt, keys, max_output_tokens=16384)
            updates = {}
            for u in (res.get("updates") or []):
                if isinstance(u, dict) and "id" in u:
                    m = re.search(r"\d+", str(u["id"]))
                    if m:
                        updates[int(m.group(0))] = u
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
        except Exception as e:
            print(f"[GEN] Narration enrich skipped: {e}", flush=True)
            break

    # Convert final Hindi narration into pure spoken Devanagari in small reliable batches
    ensure_devanagari_hi(data, keys)
    sanitize_visual_fields(data)

    def _fmt_usd(val_m: float) -> str:
        if val_m >= 1000:
            b = val_m / 1000.0
            return f"${b:.1f}B".replace(".0B", "B")
        return f"${max(1, int(round(val_m)))}M"

    def _localize_currency_en(text: str) -> str:
        s = str(text or "")
        def _inr_to_usd(m):
            num = float(m.group(1).replace(",", ""))
            unit = (m.group(2) or "").lower()
            if unit.startswith("cr"):
                return _fmt_usd(num * 0.12)
            if unit.startswith("l"):
                return f"${max(1, int(round(num * 1.2)))}K"
            return f"${max(1, int(round(num / 83.0))):,}"
        s = re.sub(r"(?:₹|Rs\.?\s*)\s*(\d[\d,]*(?:\.\d+)?)\s*(crores?|crs?|cr|lakhs?|lacs?|l)?\b", _inr_to_usd, s, flags=re.I)
        s = re.sub(r"\b(\d[\d,]*(?:\.\d+)?)\s*(crores?|crs?)\b", lambda m: _fmt_usd(float(m.group(1).replace(",", "")) * 0.12), s, flags=re.I)
        s = re.sub(r"\b(\d[\d,]*(?:\.\d+)?)\s*(lakhs?|lacs?)\b", lambda m: f"${max(1, int(round(float(m.group(1).replace(',', '')) * 1.2)))}K", s, flags=re.I)
        return s.replace("₹", "$")

    chars_map = data.get("characters", {})
    hi_t_cands = _filter_name_free_variants(data.get("title_variants_hi", []), chars_map)
    en_t_cands = [_localize_currency_en(x) for x in _filter_name_free_variants(data.get("title_variants_en", []), chars_map)]
    hi_h_cands = _filter_name_free_variants(data.get("thumbnail_hooks_hi", []), chars_map)
    en_h_cands = [_localize_currency_en(x) for x in _filter_name_free_variants(data.get("thumbnail_hooks_en", []), chars_map)]

    hi_title_win, hi_titles_ranked = pick_best_variant(
        hi_t_cands,
        data.get("episode_title_hi", f"{series_title} | Manhwa Hindi"),
    )
    en_title_win, en_titles_ranked = pick_best_variant(
        en_t_cands,
        _localize_currency_en(data.get("episode_title_en", f"{series_title} | Manhwa")),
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
    en_data["episode_title"] = _localize_currency_en(en_title_win)
    en_data["series_title"] = _localize_currency_en(en_data.get("series_title", series_title))
    if en_data.get("description_en"):
        en_data["description_en"] = _localize_currency_en(en_data["description_en"])
    en_data["thumbnail_text"] = _localize_currency_en(en_hook_win)
    en_scenes = []
    for sc in data["scenes"]:
        sc_en = dict(sc)
        sc_en["narration"] = _localize_currency_en(sc.get("narration_en", sc["narration"]))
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
