"""
Funnel analyzer: takes a viral post and uses LLM to extract:
  - hook
  - format
  - emotional trigger
  - CTA pattern
  - funnel description (how the post moves a reader toward action)

Also: insights extractor for the user's own posts after RL feedback.
"""
import json
import re
from . import ai, db


ANALYZE_PROMPT = """Analyze this viral English Threads post. Output STRICT JSON with these keys:

{
  "hook": "first 1-2 sentences verbatim",
  "format": "contrarian|story|founder_confession|observation_list|comment_bait|soft_cta|hot_take_data|other",
  "trigger": "FOMO|curiosity|validation|identity|social-proof|urgency|relatability|anger|envy",
  "cta_type": "none|comment-bait|reply-trigger|link|implicit-dm|save-trigger",
  "selling_what": "1 sentence: what is being sold or promoted, if anything",
  "funnel_pattern": "1 sentence: how this post moves a reader from scroll, to engagement, to wanting to know more, to action",
  "why_viral": "1 sentence: the single reason this got engagement"
}

POST:
"""

ANALYZE_SYSTEM = "You are a viral content strategist. Always respond with valid JSON only. No prose around the JSON."


def _safe_json_extract(text: str) -> dict:
    """Extract JSON from LLM response that might have extra prose."""
    if not text:
        return {}
    # Strip markdown fence
    text = re.sub(r"^```(?:json)?\s*", "", text.strip())
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except Exception:
        pass
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            return {}
    return {}


def analyze_viral_post(viral_id: int) -> dict | None:
    """Analyze one viral post and save the analysis JSON."""
    all_viral = db.get_viral_feed(limit=500)
    post = next((v for v in all_viral if v["id"] == viral_id), None)
    if not post:
        return None

    text = post.get("text") or ""
    if not text.strip():
        return None

    raw = ai.chat(
        system=ANALYZE_SYSTEM,
        user=ANALYZE_PROMPT + text,
        max_tokens=400,
        temperature=0.3,
    )
    analysis = _safe_json_extract(raw)
    if not analysis:
        return None

    is_selling = (
        bool(analysis.get("selling_what"))
        and analysis.get("selling_what", "").lower() not in ("", "nothing", "n/a", "none")
    )
    product_url = post.get("product_url")

    db.update_viral_analysis(
        viral_id=viral_id,
        analysis=analysis,
        is_selling=is_selling,
        product_url=product_url,
    )
    return analysis


def analyze_unanalyzed(limit: int = 20) -> int:
    """Run analysis on viral posts that don't have analysis_json yet."""
    feed = db.get_viral_feed(limit=200)
    pending = [v for v in feed if not v.get("analysis_json")]
    count = 0
    print(f"[analyzer] Found {len(pending)} unanalyzed posts. Analyzing up to {limit}...", flush=True)
    for v in pending[:limit]:
        try:
            print(f"[analyzer] Analyzing post {v['id']}...", flush=True)
            r = analyze_viral_post(v["id"])
            if r:
                count += 1
        except Exception as e:
            print(f"[analyzer] failed for {v['id']}: {e}", flush=True)
    return count


# ── Insights extractor: learn from MY posts' performance ─────────────────

INSIGHT_PROMPT = """You are reviewing one of my own posts on Threads. Based on its content and metrics, extract 1-2 SHORT, ACTIONABLE insights for future posts. Be specific.

Format:
• [insight line, max 100 chars]

POST:
{content}

METRICS:
views: {views} | likes: {likes} | replies: {replies} | reposts: {reposts}
clicks to coconect.io: {clicks} | signups: {signups}
score: {score}

Give 1-2 insights only. Each line starts with •. No preamble."""


# ── Voice fingerprint extractor ──────────────────────────────────────────

VOICE_FROM_POSTS_PROMPT = """You are analyzing one person's writing voice from their Threads posts.
Extract 5-10 SPECIFIC, durable voice rules that capture HOW this person writes.

Rules should be ACTIONABLE for future generation. Examples of good rules:
• "Opens with 'yo' or 'ok so' instead of formal openers"
• "Uses lowercase except for emphasis"
• "Short sentences, often 4-7 words"
• "Mentions specific numbers and dollar amounts"
• "Self-deprecating about being a founder"
• "Ends posts with a question OR with a one-line punchline"

BAD rules to avoid:
• "Writes about business" (too vague)
• "Has a friendly tone" (not actionable)
• "Is authentic" (meaningless)

THEIR POSTS:
{posts}

Output as bullet list. Each line starts with •. No preamble, no conclusion."""


VOICE_FROM_FEEDBACK_PROMPT = """You're refining a writing style based on user feedback.
Convert the feedback below into 1-3 SPECIFIC voice rules for future post generation.

Examples of good output:
• "Avoid corporate words like 'leverage', 'utilize', 'synergy'"
• "Hook should be a specific anecdote not a generalization"
• "No em-dashes ever"

USER GAVE THIS FEEDBACK ON A POST:
post: {post_content}
sentiment: {sentiment}
feedback: {feedback_text}

Output 1-3 bullet rules. Each starts with •. No preamble."""


def learn_voice_from_my_posts(limit: int = 20) -> dict:
    """Read your own top posted threads and distill voice rules."""
    top = db.get_my_top_posts(limit=limit)
    if not top:
        top = db.get_my_posts(limit=limit, only_posted=True)
    if not top:
        return {"ok": False, "error": "no posts to analyze yet"}

    posts_str = "\n\n---\n\n".join(
        f"[likes={p.get('likes',0)} replies={p.get('replies',0)}]\n{p.get('content','')}"
        for p in top[:limit]
    )

    raw = ai.chat(
        system="You analyze writing voices. Output is always a bullet list of specific rules.",
        user=VOICE_FROM_POSTS_PROMPT.format(posts=posts_str),
        max_tokens=600,
        temperature=0.3,
    )

    rules_added = 0
    for line in raw.split("\n"):
        line = line.strip()
        if line.startswith("•"):
            rule = line[1:].strip()
            if 10 < len(rule) < 200:
                db.add_voice_rule(rule, source="post_analysis", confidence=0.7)
                rules_added += 1

    return {"ok": True, "rules_added": rules_added, "analyzed_posts": len(top)}


def learn_voice_from_feedback(limit: int = 30) -> dict:
    """Distill unapplied feedback into voice rules. Marks feedback as applied."""
    pending = db.get_unapplied_feedback(limit=limit)
    if not pending:
        return {"ok": True, "rules_added": 0, "feedback_processed": 0}

    rules_added = 0
    processed_ids = []
    for fb in pending:
        prompt = VOICE_FROM_FEEDBACK_PROMPT.format(
            post_content=(fb.get("post_content") or "")[:600],
            sentiment=fb.get("sentiment") or "neutral",
            feedback_text=fb.get("feedback_text") or "(no text)",
        )
        try:
            raw = ai.chat(
                system="You convert user feedback into specific writing rules.",
                user=prompt,
                max_tokens=300,
                temperature=0.3,
            )
            for line in raw.split("\n"):
                line = line.strip()
                if line.startswith("•"):
                    rule = line[1:].strip()
                    if 10 < len(rule) < 200:
                        # bad sentiment → "avoid X" rules get higher confidence
                        confidence = 0.75 if fb.get("sentiment") == "bad" else 0.6
                        db.add_voice_rule(rule, source="feedback", confidence=confidence)
                        rules_added += 1
            processed_ids.append(fb["id"])
        except Exception as e:
            print(f"[voice] feedback {fb['id']} error: {e}")

    db.mark_feedback_applied(processed_ids)
    return {
        "ok": True,
        "rules_added": rules_added,
        "feedback_processed": len(processed_ids),
    }


def extract_insights_from_my_post(post_id: int) -> int:
    """Extract insights from one of my own posts after stats are in. Saves to insights table."""
    all_posts = db.get_my_posts(limit=300)
    post = next((p for p in all_posts if p["id"] == post_id), None)
    if not post or not post.get("posted"):
        return 0

    raw = ai.chat(
        system="You are a viral content strategist. Be specific and brief.",
        user=INSIGHT_PROMPT.format(
            content=post["content"],
            views=post.get("views", 0),
            likes=post.get("likes", 0),
            replies=post.get("replies", 0),
            reposts=post.get("reposts", 0),
            clicks=post.get("clicks", 0),
            signups=post.get("signups", 0),
            score=post.get("score", 0),
        ),
        max_tokens=250,
        temperature=0.4,
    )

    score = post.get("score", 0)
    confidence = min(0.95, 0.4 + score / 500.0)
    saved = 0
    for line in raw.split("\n"):
        line = line.strip()
        if line.startswith("•"):
            insight = line[1:].strip()
            if insight:
                db.save_insight(
                    text=insight,
                    category=post.get("format"),
                    confidence=confidence,
                )
                saved += 1
    return saved
