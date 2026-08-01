"""
Generator for "real human" English Threads posts that drive leads to coconect.io.

Key principles baked into the prompt:
  - NO em-dashes (huge AI tell)
  - NO "as a [founder/operator]" framings
  - NO listicle-with-perfect-emojis
  - lowercase ok, typos rare but allowed
  - specific anecdotes > generic statements
  - Threads loves arguments → end with hook that begs replies
  - CTA must feel like a friend recommending, not a brand pitch
"""
import re
import json
import random
import time
from typing import Optional

from . import db, ai
from .config import MY_HANDLE
from .logger import get_logger

log = get_logger("gen")


PRODUCT_CONTEXT = f"""
PRODUCT YOU ARE PROMOTING: coconect.io
WHAT IT IS: curated small-group dinners (4-5 people) for ambitious 18-35 founders, operators, investors, builders. Every Saturday.
THE SECRET SAUCE: NO RANDOMNESS. The algorithm parses your real LinkedIn profile, extracts your hard skills and experience into a 'Give/Ask' vector, and seats you ONLY with people who need your exact skills.
PRICING: $19/mo (1 dinner), $29/mo (2 dinners), $49/mo (weekly).
THE PAIN IT FIXES: founder loneliness, networking-event fatigue, surface-level professional connections.
ACCOUNT: @{MY_HANDLE} on Threads (founder posting in their own voice)
"""


SYSTEM_PROMPT = """You write viral English Threads posts that don't read like AI.

Your job: write ONE Threads post that gets engagement AND drives signups to coconect.io.

THE VOICE — strict rules (DE-AI FRAMEWORK INTEGRATION):
✗ NO AI FILLERS: Never use "Moreover", "Additionally", "In conclusion", "It is important to note".
✗ BURSTINESS: You must use a highly variable sentence rhythm. Mix 2-word fragments with longer, complex sentences. Avoid uniform sentence lengths.
✗ PERPLEXITY: Use unexpected, less predictable word choices. Avoid typical AI adjectives like "game-changing", "crucial", "delve".
✗ MICRO-SIGNALS: Insert human conversational quirks ("Honestly", "The part that annoyed me was", "anyway.").
✗ NEVER use em-dashes (—). Use periods, commas, or line breaks.
✗ NEVER start with "As a founder/operator/builder..."
✗ NEVER use perfect parallel structure listicles with emojis.
✗ NEVER end with "thoughts?" or "what do you think?"

TIMING INSIGHT: The best times to post are weekday mornings (6 a.m. to 11 a.m.), especially Thursday 9 a.m. and Wednesday 12 p.m. Assume this post is going out at a peak time for professionals commuting or taking a break.

OUTPUT FORMAT: You MUST return a valid JSON object with EXACTLY two keys:
1. "post": The exact text of the Threads post.
2. "explanation": An OBJECT with EXACTLY these six string keys. Ground EVERY point in the
   DEEP-RESEARCH DATA block: quote real post URLs, real @handles and real numbers from it.
   NEVER invent stats. If the data block is empty, say "no data scraped yet" for that point.
   - "similar_posts": "Which specific scraped post(s) this echoes. Quote the URL + its exact likes/replies, and say what a comparable angle earned."
   - "deep_research_insights": "What the parser pulled from the feed that shaped this — reference the actual posts/handles and the counts (e.g. 'scanned N posts, M sell')."
   - "format_comparison": "How THIS format stacks up vs the other formats/posts seen in the feed — which drives more replies and why."
   - "expert_opinion": "The engagement psychology + timing logic (weekday-morning peak, reply-bait) behind the choice."
   - "knowledge_base": "Which exact voice rules / KB insights were applied, and how many exist (cite the counts from the data block)."
   - "our_experience": "How this builds on our own past posts — cite our real numbers. If a format underperformed once, note we're still testing, not writing it off."
"""


FORMATS = {
    "contrarian": "Make a claim that splits the room. Something half your audience will agree with and half will fight you on. Don't soften it. Don't add 'thoughts?'",
    "specific_story": "Tell ONE real-sounding story with a specific time, place, person, and dollar amount or number. End on an observation, not a moral.",
    "founder_confession": "Admit something founders aren't supposed to admit (loneliness, doubt, jealousy, burnout, the cost of saying no). Be specific. No platitudes.",
    "observation_list": "3-5 short observations. Each one its own line. Things people quietly relate to. No emojis at line starts. End on the sharpest one.",
    "comment_bait": "Ask a question that has a thousand possible answers and no right one. Make people want to argue or one-up each other in replies. Last line should pull a reply.",
    "soft_cta": "Tell a 2-3 line story or observation. Then connect it to coconect.io as a casual mention, the way you'd text a friend a link. Not a pitch.",
    "hot_take_data": "Open with a data point or stat (real or directionally true). Riff on what it means. End with a slightly provocative implication.",
}


def _pick_formats(n: int = 5) -> list[str]:
    """Pick 5 formats, weighted by what's performing. Always include soft_cta once."""
    perf = db.get_format_performance()

    base_formats = [f for f in FORMATS.keys() if f != "soft_cta"]

    if perf:
        weights = []
        for f in base_formats:
            w = perf.get(f, {}).get("avg_score", 1.0) or 1.0
            weights.append(max(w, 0.5))
        chosen = random.choices(base_formats, weights=weights, k=n - 1)
    else:
        random.shuffle(base_formats)
        chosen = (base_formats * 3)[:n - 1]

    chosen.append("soft_cta")
    random.shuffle(chosen)
    return chosen


def _post_url(v: dict) -> str | None:
    """Build a real Threads permalink from a viral_posts row (needs code)."""
    h, code = v.get("author_handle"), v.get("code")
    if h and code:
        return f"https://www.threads.com/@{h}/post/{code}"
    return None


def _research_stats() -> dict:
    """Real numbers for the explanation + UI (no hallucinated counts)."""
    vc = db.get_viral_count()  # {total, selling}
    return {
        "feed_analyzed": vc.get("total", 0),
        "selling": vc.get("selling", 0),
        "kb_insights": len(db.get_insights(limit=1000)),
        "voice_rules": len(db.get_voice_rules(limit=1000)),
        "my_posts": len(db.get_my_posts(limit=1000)),
        "my_top_posts": len(db.get_my_top_posts(limit=1000)),
    }


def _source_posts(limit: int = 5) -> list[dict]:
    """The real scraped posts this generation draws on — with URLs + exact stats.
    Prefer posts we can actually link (have a shortcode), then by engagement."""
    viral = db.get_viral_feed(limit=40)
    viral.sort(
        key=lambda v: (
            1 if (v.get("author_handle") and v.get("code")) else 0,      # linkable first
            (v.get("likes") or 0) + (v.get("replies") or 0) * 3,          # then engagement
        ),
        reverse=True,
    )
    viral = viral[:limit]
    out = []
    for v in viral:
        out.append({
            "url": _post_url(v),
            "handle": v.get("author_handle"),
            "likes": int(v.get("likes") or 0),
            "replies": int(v.get("replies") or 0),
            "reposts": int(v.get("reposts") or 0),
            "virality": v.get("virality_score"),
            "source": (v.get("source") or "").split(":")[0],
            "text_preview": (v.get("text") or "").replace("\n", " ")[:140],
        })
    return out


def _build_viral_context(limit: int = 5) -> str:
    """Real scraped posts as grounding — the model MUST cite these by URL + stats."""
    sources = _source_posts(limit=limit)
    stats = _research_stats()
    if not sources:
        return "\n\nDEEP-RESEARCH DATA: none scraped yet (feed empty). Say so honestly.\n"

    out = (f"\n\n=== DEEP-RESEARCH DATA (real, from the Threads parser) ===\n"
           f"Scanned {stats['feed_analyzed']} feed posts ({stats['selling']} that sell). "
           f"Knowledge base: {stats['kb_insights']} insights, {stats['voice_rules']} voice rules. "
           f"Our history: {stats['my_posts']} posts, {stats['my_top_posts']} with real traction.\n"
           f"Cite these EXACT posts (URL + numbers) in your explanation — do NOT invent stats:\n")
    for s in sources:
        out += (f"\n• {s['url'] or '(no url)'} | @{s['handle'] or '?'} "
                f"| {s['likes']} likes, {s['replies']} replies, {s['reposts']} reposts "
                f"| virality {s['virality']}\n  \"{s['text_preview']}\"\n")
    return out


def _build_my_top_context(limit: int = 3) -> str:
    """Show what's working from your own posts, with a note on experimentation."""
    top = db.get_my_top_posts(limit=limit)
    out = f"\n\n=== YOUR (@{MY_HANDLE}) PAST PERFORMANCE & ANALYTICS ===\n"
    if top:
        out += "WHAT WORKED WELL RECENTLY:\n"
        for p in top:
            out += f"\n--- score {p.get('score', 0):.0f} ({p.get('views', 0):,} views, {p.get('replies', 0)} replies) ---\n"
            out += p["content"][:400] + "\n"
    else:
        out += "No past data yet. You are starting fresh.\n"
        
    out += "\nNOTE ON EXPERIMENTATION: Analyze our past experience, but do not exaggerate it. If one format or angle didn't work well, do NOT cross it out completely. Sometimes the format is good but the execution or timing was off. Keep iterating.\n"
    return out


def _build_insights_context(limit: int = 8) -> str:
    """Accumulated learnings from RL feedback."""
    ins = db.get_insights(limit=limit)
    if not ins:
        return ""

    out = "\n\nINSIGHTS LEARNED FROM PAST POSTS (apply them):\n"
    for i in ins:
        out += f"• {i['insight']}\n"
    return out


def _build_voice_context(limit: int = 15) -> str:
    """Distilled voice rules — the most important context for style fidelity."""
    rules = db.get_voice_rules(limit=limit)
    if not rules:
        return ""

    out = "\n\n=== HARD VOICE RULES (must follow — these are what makes posts sound like ME, not AI) ===\n"
    for r in rules:
        out += f"• {r['rule']}\n"
    return out


def _build_recent_feedback_context(limit: int = 6) -> str:
    """Most recent user feedback on past generations — even before it's distilled into voice."""
    fb = db.get_recent_feedback(limit=limit)
    if not fb:
        return ""

    bad = [f for f in fb if f.get("sentiment") == "bad" and f.get("feedback_text")]
    good = [f for f in fb if f.get("sentiment") == "good" and f.get("feedback_text")]

    if not bad and not good:
        return ""

    out = "\n\n=== RECENT FEEDBACK FROM ME (the founder) — APPLY IMMEDIATELY ===\n"
    for f in bad[:4]:
        post_preview = (f.get("post_content") or "")[:80].replace("\n", " ")
        out += f'• I HATED this post → "{post_preview}..." — because: {f["feedback_text"]}\n'
    for f in good[:3]:
        post_preview = (f.get("post_content") or "")[:80].replace("\n", " ")
        out += f'• I LIKED this post → "{post_preview}..." — because: {f["feedback_text"]}\n'
    return out


def _clean(text: str) -> str:
    """Strip common AI tells from generated text."""
    # Remove em-dashes (replace with comma + space)
    text = text.replace("—", ",").replace("–", "-")
    # Strip wrapping quotes if model added them
    text = text.strip()
    if text.startswith('"') and text.endswith('"'):
        text = text[1:-1].strip()
    # Strip "Here's the post:" type prefixes
    for prefix in ["here's the post:", "here is the post:", "post:", "tweet:"]:
        if text.lower().startswith(prefix):
            text = text[len(prefix):].strip()
    return text


def _salvage_post_json(raw: str) -> tuple[str, object, str]:
    """
    Turn a (possibly truncated / fenced / malformed) LLM JSON reply into a clean
    (content, explanation) pair. Returns (content, explanation, status) where
    status is 'ok' | 'salvaged' | 'fail'. This is what stops a truncated reply
    from leaking a raw `{ "post": "...` string into the post body.
    """
    raw = (raw or "").strip()

    # Strip markdown code fences if the model wrapped the JSON.
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw).strip()

    # 1) Clean parse — the happy path.
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            exp = data.get("explanation", {})
            if isinstance(exp, str):
                try:
                    exp = json.loads(exp)
                except Exception:
                    pass
            return _clean(str(data.get("post", ""))), exp, "ok"
    except Exception:
        pass

    # 2) Salvage — pull the "post" string even if the JSON is cut off mid-object.
    m = re.search(r'"post"\s*:\s*"((?:[^"\\]|\\.)*)', raw)
    if m:
        captured = m.group(1)
        try:
            # Re-wrap and parse so \n \" \uXXXX and emojis decode correctly.
            post = json.loads('"' + captured + '"')
        except Exception:
            post = captured
        exp = {}
        em = re.search(r'"explanation"\s*:\s*(\{.*)', raw, re.DOTALL)
        if em:
            try:
                exp = json.loads(em.group(1))
            except Exception:
                exp = {}
        return _clean(post), exp, "salvaged"

    # 3) Total fail — no recoverable post text.
    return "", {}, "fail"


def generate_post(format: str, viral_context: str = "",
                  my_top_context: str = "", insights_context: str = "",
                  past_today: list[dict] = None,
                  inspired_by: dict = None,
                  sources: list[dict] = None, stats: dict = None) -> dict:
    """Generate a single post in the given format."""
    past_today = past_today or []

    past_section = ""
    if past_today:
        past_section = "\n\nPOSTS ALREADY WRITTEN TODAY (don't repeat the angle):\n"
        for pt in past_today:
            past_section += f"\n---\n{pt['content'][:250]}...\n"

    inspired_section = ""
    if inspired_by:
        inspired_section = f"\n\nUSE THIS VIRAL POST AS A STRUCTURAL TEMPLATE (steal the rhythm, not the words):\n{inspired_by.get('text', '')[:500]}\n"

    voice_context = _build_voice_context(limit=15)
    feedback_context = _build_recent_feedback_context(limit=6)

    user_prompt = f"""{PRODUCT_CONTEXT}

FORMAT FOR THIS POST: {format}
WHAT THIS FORMAT DOES: {FORMATS[format]}
{voice_context}
{feedback_context}
{viral_context}
{my_top_context}
{insights_context}
{past_section}
{inspired_section}

Output ONLY a JSON object with "post" and "explanation" keys.
"""

    raw = ai.chat(system=SYSTEM_PROMPT, user=user_prompt, max_tokens=800, temperature=0.95, json_mode=True)
    content, explanation, status = _salvage_post_json(raw)
    if status == "ok":
        log.info("post ok       format=%-18s (%d chars)", format, len(content))
    else:
        log.warning("post %-9s format=%-18s raw_preview=%r", status, format, (raw or "")[:90])

    # Attach REAL sources + stats so the UI shows true links/numbers, not the
    # model's paraphrase. Merged over whatever the model wrote.
    if isinstance(explanation, dict):
        if sources:
            explanation["sources"] = sources
        if stats:
            explanation["stats"] = stats

    hook = content.split("\n")[0][:120] if content else ""

    return {"content": content, "explanation": explanation, "hook": hook, "format": format}


def refine_my_draft(draft: str, format: str = None, variants: int = 3,
                    instructions: str = "") -> list[dict]:
    """
    Take a rough draft/idea from the user and polish it into Threads posts.
    Returns N variants saved to my_posts.
    """
    draft = (draft or "").strip()
    if not draft:
        return []

    # If no format given, pick one based on draft shape (heuristic + LLM-friendly default)
    if not format or format not in FORMATS:
        format = _guess_format_from_draft(draft)

    viral_ctx = _build_viral_context(limit=3)
    my_top_ctx = _build_my_top_context(limit=3)
    insights_ctx = _build_insights_context(limit=6)
    voice_ctx = _build_voice_context(limit=15)
    feedback_ctx = _build_recent_feedback_context(limit=4)

    extra_instructions = ""
    if instructions.strip():
        extra_instructions = f"\n\nEXTRA INSTRUCTIONS FROM ME:\n{instructions.strip()}\n"

    results = []
    for i in range(max(1, min(variants, 4))):
        user_prompt = f"""{PRODUCT_CONTEXT}

I wrote a rough draft of a Threads post. Polish it into a viral-quality post.
Keep MY idea and the specific details I included. Improve hook, rhythm, ending.
Do NOT add new claims I didn't make. Do NOT smooth it into AI-speak.

MY DRAFT:
{draft}

POLISH IT IN THIS FORMAT: {format} — {FORMATS.get(format, "viral Threads post")}
{extra_instructions}
{voice_ctx}
{feedback_ctx}
{viral_ctx}
{my_top_ctx}
{insights_ctx}

Output ONLY a JSON object with "post" and "explanation" keys.
"""

        # Temperature varies per variant so we get genuine alternatives
        temp = 0.7 + (i * 0.15)
        raw = ai.chat(system=SYSTEM_PROMPT, user=user_prompt, max_tokens=800, temperature=temp, json_mode=True)
        content, explanation, status = _salvage_post_json(raw)
        log.info("refine variant %d parse=%s (%d chars)", i + 1, status, len(content))

        time.sleep(1.2)  # gentle spacing for Gemini free-tier RPM

        hook = content.split("\n")[0][:120] if content else ""

        new_id = db.save_my_post(content=content, format=format, hook=hook,
                                 explanation=json.dumps(explanation) if isinstance(explanation, dict) else explanation)
        results.append({
            "id": new_id,
            "content": content,
            "explanation": explanation,
            "hook": hook,
            "format": format,
            "variant": i + 1,
        })

    return results


def _guess_format_from_draft(draft: str) -> str:
    """Light heuristic to pick a format based on draft shape."""
    d = draft.lower()
    if "?" in draft and len(draft) < 200:
        return "comment_bait"
    if any(w in d for w in ["last week", "last night", "yesterday", "at dinner", "today i"]):
        return "specific_story"
    if any(w in d for w in ["i was wrong", "i admit", "i'm scared", "i feel"]):
        return "founder_confession"
    if any(w in d for w in ["coconect.io", "my product", "my app"]):
        return "soft_cta"
    if any(w in d for w in ["unpopular", "hot take", "wrong", "actually"]):
        return "contrarian"
    if any(w in d for w in ["1.", "2.", "•", "first,", "second,"]):
        return "observation_list"
    return "specific_story"


def regenerate_with_feedback(original_post_id: int, feedback_text: str) -> dict:
    """
    Take an existing my_post, apply user feedback, return a new version.
    The original stays in DB; the new version is also saved.
    """
    all_posts = db.get_my_posts(limit=500)
    original = next((p for p in all_posts if p["id"] == original_post_id), None)
    if not original:
        return {"ok": False, "error": "post not found"}

    fmt = original.get("format") or "soft_cta"
    viral_ctx = _build_viral_context(limit=4)
    my_top_ctx = _build_my_top_context(limit=3)
    insights_ctx = _build_insights_context(limit=8)
    voice_ctx = _build_voice_context(limit=15)
    feedback_ctx = _build_recent_feedback_context(limit=6)

    user_prompt = f"""{PRODUCT_CONTEXT}

You wrote this post. The founder of coconect.io gave feedback. Rewrite it.

ORIGINAL POST:
{original['content']}

FORMAT IT SHOULD STAY IN: {fmt} — {FORMATS.get(fmt, 'viral Threads post')}

THE FOUNDER'S FEEDBACK (apply this — this is the most important signal):
{feedback_text}

{voice_ctx}
{feedback_ctx}
{viral_ctx}
{my_top_ctx}
{insights_ctx}

Rewrite. Output ONLY a JSON object with "post" and "explanation" keys.
"""

    raw = ai.chat(system=SYSTEM_PROMPT, user=user_prompt, max_tokens=800, temperature=0.9, json_mode=True)
    new_content, new_explanation, status = _salvage_post_json(raw)
    log.info("regenerate #%s parse=%s (%d chars)", original_post_id, status, len(new_content))

    new_hook = new_content.split("\n")[0][:120] if new_content else ""

    new_id = db.save_my_post(
        content=new_content,
        format=fmt,
        hook=new_hook,
        inspired_by_viral_id=original.get("inspired_by_viral_id"),
        explanation=json.dumps(new_explanation) if isinstance(new_explanation, dict) else new_explanation,
    )

    # Save the feedback that drove this rewrite
    db.save_feedback(
        post_id=original_post_id,
        sentiment="bad",
        feedback_text=f"REGEN→#{new_id}: {feedback_text}",
    )

    return {
        "ok": True,
        "original_id": original_post_id,
        "new_id": new_id,
        "content": new_content,
        "explanation": new_explanation,
        "format": fmt,
    }


def generate_daily_batch(n: int = 5, inspired_by_viral_id: Optional[int] = None) -> list[dict]:
    """Generate N posts for today, picking formats by RL weights."""
    formats = _pick_formats(n)
    log.info("── batch start: n=%d formats=%s ──", n, formats)
    _t_batch = time.time()

    viral_ctx = _build_viral_context(limit=5)
    my_top_ctx = _build_my_top_context(limit=3)
    insights_ctx = _build_insights_context(limit=8)
    sources = _source_posts(limit=5)     # real posts w/ URLs+stats → attached to every explanation
    stats = _research_stats()            # real counts → attached to every explanation

    inspired_post = None
    if inspired_by_viral_id:
        all_viral = db.get_viral_feed(limit=200)
        inspired_post = next((v for v in all_viral if v["id"] == inspired_by_viral_id), None)

    results = []
    past_today: list[dict] = []
    for i, fmt in enumerate(formats, 1):
        try:
            post = generate_post(
                format=fmt,
                viral_context=viral_ctx,
                my_top_context=my_top_ctx,
                insights_context=insights_ctx,
                past_today=past_today,
                inspired_by=inspired_post,
                sources=sources,
                stats=stats,
            )
        except Exception as e:
            log.error("post FAILED format=%s: %s", fmt, e)
            post = {"content": f"[generation failed: {e}]", "hook": "", "format": fmt}
        time.sleep(1.2)  # gentle spacing for Gemini free-tier RPM

        post_id = db.save_my_post(
            content=post["content"],
            format=fmt,
            hook=post["hook"],
            inspired_by_viral_id=inspired_by_viral_id,
            explanation=json.dumps(post.get("explanation")) if isinstance(post.get("explanation"), dict) else post.get("explanation"),
        )
        post["id"] = post_id
        post["number"] = i
        results.append(post)
        past_today.append({"content": post["content"]})

    # Pick the best post out of the 5
    if results:
        best_post_idx = 0
        top_pick_explanation = "This post uses a strong hook and clear CTA."
        
        pick_prompt = "Here are the generated Threads posts:\n"
        for idx, p in enumerate(results):
            pick_prompt += f"[{idx}] {p['content']}\n\n"
        pick_prompt += "Which one is the most likely to go viral and drive signups based on human psychology and Threads algorithm? Output ONLY a JSON object with 'best_index' (integer) and 'reason' (string explanation)."
        
        try:
            raw_pick = ai.chat(system="You are an expert social media manager.", user=pick_prompt, max_tokens=400, temperature=0.7, json_mode=True)
            pick_data = json.loads(raw_pick)
            best_idx = int(pick_data.get("best_index", 0))
            if 0 <= best_idx < len(results):
                best_post_idx = best_idx
                top_pick_explanation = pick_data.get("reason", "")
        except Exception as e:
            log.warning("top-pick selection failed (%s), defaulting to first", e)

        results[best_post_idx]["is_top_pick"] = True
        results[best_post_idx]["top_pick_explanation"] = top_pick_explanation
        log.info("── batch done in %.1fs: %d posts, top_pick=#%s ──",
                 time.time() - _t_batch, len(results), results[best_post_idx].get("id"))

    return results
