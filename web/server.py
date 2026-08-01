"""
Flask web server for the coconect.io Threads service.

Routes:
  GET  /                        — single-page web UI
  GET  /api/dashboard           — summary numbers for the homepage
  GET  /api/viral               — list of viral posts (paginated)
  POST /api/viral/add           — manually add a viral post
  POST /api/viral/scrape-url    — scrape a Threads URL
  POST /api/viral/scrape-keyword — scrape Threads by keyword
  POST /api/viral/<id>/analyze  — run LLM funnel analysis on one viral post
  GET  /api/my-posts            — list user's own posts
  POST /api/generate            — generate 5 fresh posts
  POST /api/my-posts/<id>/stats — submit engagement stats
  POST /api/my-posts/<id>/learn — extract insights from a posted post
  GET  /api/insights            — top insights
  GET  /api/account/refresh     — refresh own-account snapshot
  GET  /api/config              — public UI config (handle, brand)
  GET  /api/format-performance  — what's working
"""
import os
import sys
import webbrowser
import threading
from pathlib import Path

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

# Add parent dir so "from web import ..." works when running this file directly
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from web import db, scraper, generator, analyzer, ai
from web.bot import bot_instance
from web.config import BRAND_NAME, MY_HANDLE


app = Flask(__name__, static_folder="static", static_url_path="")
CORS(app)


# ── HTML ──────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


# ── Dashboard ─────────────────────────────────────────────────────────────

@app.route("/api/dashboard")
def api_dashboard():
    summary = db.dashboard_summary()
    perf = db.get_format_performance()
    ai_ok, ai_label = ai.is_configured()
    return jsonify({
        "summary": summary,
        "format_performance": perf,
        "ai_backend": ai_label,
        "ai_configured": ai_ok,
        "brightdata_configured": scraper.is_brightdata_configured(),
    })


# ── Viral feed ────────────────────────────────────────────────────────────

@app.route("/api/viral")
def api_viral():
    only_selling = request.args.get("only_selling") in ("1", "true", "yes")
    limit = int(request.args.get("limit", 50))
    return jsonify(db.get_viral_feed(limit=limit, only_selling=only_selling))


@app.route("/api/viral/add", methods=["POST"])
def api_viral_add():
    data = request.json or {}
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "text required"}), 400
    vid = scraper.add_viral_manually(
        text=text,
        author=data.get("author"),
        views=int(data.get("views") or 0),
        likes=int(data.get("likes") or 0),
        replies=int(data.get("replies") or 0),
        reposts=int(data.get("reposts") or 0),
        source_url=data.get("source_url"),
    )
    return jsonify({"ok": True, "id": vid})


@app.route("/api/viral/scrape-url", methods=["POST"])
def api_viral_scrape_url():
    data = request.json or {}
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "url required"}), 400
    result = scraper.scrape_single_post(url)
    if not result:
        return jsonify({"ok": False, "error": "could not scrape (try manual add)"}), 200
    return jsonify({"ok": True, "result": result})


@app.route("/api/viral/scrape-keyword", methods=["POST"])
def api_viral_scrape_keyword():
    """Synchronous keyword scrape (clamped to fit serverless timeout)."""
    data = request.json or {}
    query = (data.get("query") or "").strip()
    # On serverless we have ~60s; each scrape takes 2-4s → cap at 5 per call
    limit = min(int(data.get("limit") or 5), 5)
    if not query:
        return jsonify({"error": "query required"}), 400
    result = scraper.scrape_keyword(query=query, limit=limit)
    return jsonify(result)


@app.route("/api/discover/now", methods=["POST"])
def api_discover_now():
    """
    On-demand discovery across ALL active seed keywords.
    Tries every available scraping method, returns honest status.
    """
    keywords = db.get_seed_keywords(only_active=True)
    if not keywords:
        return jsonify({
            "ok": False,
            "error": "no keywords set. add some on this tab first.",
            "total_scraped": 0,
        })

    has_js = scraper.has_js_rendering()
    summary = {
        "ok": True,
        "has_web_unlocker": has_js,
        "keywords_tried": [],
        "total_scraped": 0,
        "hint": None,
    }

    # On serverless we have 60s — limit to 3 keywords × 4 posts each = ~36s max
    for kw_row in keywords[:3]:
        kw = kw_row["keyword"]
        try:
            r = scraper.scrape_keyword(query=kw, limit=4)
            scraped = r.get("scraped", 0)
            db.mark_keyword_run(kw, scraped)
            summary["keywords_tried"].append({
                "keyword": kw,
                "found": r.get("found", 0),
                "scraped": scraped,
                "ok": r.get("ok", False),
                "error": r.get("error"),
            })
            summary["total_scraped"] += scraped
        except Exception as e:
            summary["keywords_tried"].append({"keyword": kw, "error": str(e)})

    if summary["total_scraped"] == 0:
        if not has_js:
            summary["hint"] = (
                "Add a Web Unlocker zone in Bright Data — your current datacenter "
                "proxy can't render JavaScript, which Threads requires for search. "
                "Until then, use 'Paste manually' below with viral posts you've seen."
            )
        else:
            summary["hint"] = (
                "Web Unlocker is configured but search returned nothing. "
                "Threads may have rate-limited; try again in a few min or use manual paste."
            )

    return jsonify(summary)


@app.route("/api/viral/<int:vid>/analyze", methods=["POST"])
def api_viral_analyze(vid: int):
    analysis = analyzer.analyze_viral_post(vid)
    if not analysis:
        return jsonify({"ok": False, "error": "analysis failed"}), 500
    return jsonify({"ok": True, "analysis": analysis})


# ── My posts ──────────────────────────────────────────────────────────────

@app.route("/api/my-posts")
def api_my_posts():
    only_posted = request.args.get("only_posted") in ("1", "true", "yes")
    limit = int(request.args.get("limit", 50))
    return jsonify(db.get_my_posts(limit=limit, only_posted=only_posted))


@app.route("/api/refine", methods=["POST"])
def api_refine():
    """User pastes a draft/idea — AI polishes it into N variants."""
    data = request.json or {}
    draft = (data.get("draft") or "").strip()
    if not draft:
        return jsonify({"ok": False, "error": "draft required"}), 400
    if len(draft) > 4000:
        return jsonify({"ok": False, "error": "draft too long (max 4000 chars)"}), 400

    variants = int(data.get("variants") or 3)
    format = data.get("format")  # optional, generator will guess if missing
    instructions = data.get("instructions") or ""

    try:
        results = generator.refine_my_draft(
            draft=draft,
            format=format,
            variants=variants,
            instructions=instructions,
        )
        return jsonify({"ok": True, "posts": results, "input_draft": draft})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/generate", methods=["POST"])
def api_generate():
    data = request.json or {}
    n = int(data.get("n") or 5)
    inspired_by = data.get("inspired_by_viral_id")
    try:
        posts = generator.generate_daily_batch(n=n, inspired_by_viral_id=inspired_by)
        return jsonify({"ok": True, "posts": posts})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


@app.route("/api/my-posts/import-url", methods=["POST"])
def api_my_posts_import_url():
    """Import a single Threads post URL as one of MY posts (with scraped metrics)."""
    data = request.json or {}
    url = (data.get("url") or "").strip()
    handle = data.get("handle", MY_HANDLE)
    if not url:
        return jsonify({"ok": False, "error": "url required"}), 400
    result = scraper.import_my_post_from_url(url, my_handle=handle)
    return jsonify(result or {"ok": False, "error": "unknown"})


@app.route("/api/my-posts/import-bulk", methods=["POST"])
def api_my_posts_import_bulk():
    """Import multiple URLs at once (one per line)."""
    data = request.json or {}
    raw = data.get("urls") or ""
    handle = data.get("handle", MY_HANDLE)
    if isinstance(raw, str):
        urls = [u for u in raw.splitlines() if u.strip()]
    else:
        urls = list(raw)
    if not urls:
        return jsonify({"ok": False, "error": "no urls"}), 400
    # Serverless: cap at 10 URLs per request (~30s of fetches). For more, call again.
    if len(urls) > 10:
        return jsonify({
            "ok": False,
            "error": f"max 10 URLs per request on serverless ({len(urls)} sent). split into batches.",
        }), 400

    result = scraper.import_my_posts_bulk(urls, my_handle=handle)
    return jsonify({"ok": True, **result})


@app.route("/api/my-posts/<int:pid>/stats", methods=["POST"])
def api_post_stats(pid: int):
    data = request.json or {}
    score = db.update_my_post_stats(
        post_id=pid,
        views=int(data.get("views") or 0),
        likes=int(data.get("likes") or 0),
        replies=int(data.get("replies") or 0),
        reposts=int(data.get("reposts") or 0),
        clicks=int(data.get("clicks") or 0),
        signups=int(data.get("signups") or 0),
        notes=data.get("notes"),
    )
    return jsonify({"ok": True, "score": score})


@app.route("/api/my-posts/<int:pid>/schedule", methods=["POST"])
def schedule_post_ep(pid):
    data = request.json or {}
    scheduled_at = data.get("scheduled_at")
    if not scheduled_at:
        return jsonify({"error": "scheduled_at is required"}), 400
    res = db.schedule_my_post(pid, scheduled_at)
    return jsonify(res)
@app.route("/api/my-posts/<int:pid>/learn", methods=["POST"])
def api_post_learn(pid: int):
    saved = analyzer.extract_insights_from_my_post(pid)
    return jsonify({"ok": True, "insights_saved": saved})


# ── Inline feedback + regenerate ──────────────────────────────────────────

@app.route("/api/my-posts/<int:pid>/feedback", methods=["POST"])
def api_post_feedback(pid: int):
    """User gives quick feedback on a generated post."""
    data = request.json or {}
    sentiment = data.get("sentiment")  # 'good' | 'bad' | 'mixed'
    text = data.get("feedback_text") or ""
    db.save_feedback(pid, sentiment=sentiment, feedback_text=text)

    # If there's text feedback, immediately distill into voice rules
    rules_added = 0
    if text.strip():
        try:
            r = analyzer.learn_voice_from_feedback(limit=5)
            rules_added = r.get("rules_added", 0)
        except Exception as e:
            print(f"[feedback] voice learn error: {e}")

    return jsonify({"ok": True, "rules_added": rules_added})


@app.route("/api/my-posts/<int:pid>/regenerate", methods=["POST"])
def api_post_regenerate(pid: int):
    """Rewrite a post applying user feedback. Returns the new version."""
    data = request.json or {}
    feedback_text = (data.get("feedback_text") or "").strip()
    if not feedback_text:
        return jsonify({"ok": False, "error": "feedback_text required"}), 400
    try:
        result = generator.regenerate_with_feedback(pid, feedback_text)
        return jsonify(result)
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500


# ── Bot API ───────────────────────────────────────────────────────────────

@app.route("/api/bot/status", methods=["GET"])
def api_bot_status():
    return jsonify(bot_instance.get_status())

@app.route("/api/bot/start", methods=["POST"])
def api_bot_start():
    bot_instance.wake_up()
    return jsonify({"ok": True})

@app.route("/api/bot/feedback", methods=["POST"])
def api_bot_feedback_general():
    data = request.json or {}
    text = (data.get("feedback_text") or "").strip()
    if not text:
        return jsonify({"ok": False, "error": "Feedback text required"}), 400
    
    success = bot_instance.apply_feedback(text)
    if not success:
        return jsonify({"ok": False, "error": "Bot is not in READY state"}), 400
    
    return jsonify({"ok": True})

# ── Voice profile ─────────────────────────────────────────────────────────

@app.route("/api/voice", methods=["GET"])
def api_voice_get():
    return jsonify(db.get_voice_rules(limit=50))


@app.route("/api/voice/learn", methods=["POST"])
def api_voice_learn():
    """Re-distill voice rules from my_posts + all pending feedback."""
    from_posts = analyzer.learn_voice_from_my_posts(limit=20)
    from_feedback = analyzer.learn_voice_from_feedback(limit=50)
    return jsonify({
        "ok": True,
        "from_posts": from_posts,
        "from_feedback": from_feedback,
        "current_rules": len(db.get_voice_rules(limit=100)),
    })


@app.route("/api/voice/<int:rid>", methods=["DELETE"])
def api_voice_delete(rid: int):
    db.delete_voice_rule(rid)
    return jsonify({"ok": True})


@app.route("/api/voice/add", methods=["POST"])
def api_voice_add():
    """User manually adds a voice rule."""
    data = request.json or {}
    rule = (data.get("rule") or "").strip()
    if not rule:
        return jsonify({"ok": False, "error": "rule required"}), 400
    db.add_voice_rule(rule, source="manual", confidence=0.85)
    return jsonify({"ok": True})


# ── Insights & performance ────────────────────────────────────────────────

@app.route("/api/insights")
def api_insights():
    limit = int(request.args.get("limit", 30))
    return jsonify(db.get_insights(limit=limit))


@app.route("/api/format-performance")
def api_format_perf():
    return jsonify(db.get_format_performance())


# ── UI config ─────────────────────────────────────────────────────────────

@app.route("/api/config", methods=["GET"])
def api_config():
    """Non-secret settings the front-end needs to render itself."""
    return jsonify({"handle": MY_HANDLE, "brand": BRAND_NAME})


# ── My account snapshot ───────────────────────────────────────────────────

@app.route("/api/account/refresh", methods=["POST", "GET"])
def api_account_refresh():
    handle = request.args.get("handle", MY_HANDLE)
    result = scraper.snapshot_my_account(handle=handle)
    return jsonify(result)


@app.route("/api/account/sync", methods=["POST"])
def api_account_sync():
    """Pull EVERY visible post from the pinned account into my_posts."""
    data = request.json or {}
    handle = data.get("handle") or MY_HANDLE
    limit = min(int(data.get("limit") or 20), 30)
    result = scraper.sync_my_profile(handle=handle, limit=limit)
    return jsonify(result)


# ── Seed keywords ─────────────────────────────────────────────────────────

@app.route("/api/keywords", methods=["GET"])
def api_keywords_list():
    return jsonify(db.get_seed_keywords())


@app.route("/api/keywords/add", methods=["POST"])
def api_keyword_add():
    data = request.json or {}
    keyword = (data.get("keyword") or "").strip().lower()
    if not keyword:
        return jsonify({"ok": False, "error": "keyword required"}), 400
    db.add_seed_keyword(keyword)
    return jsonify({"ok": True})


@app.route("/api/keywords/remove", methods=["POST"])
def api_keyword_remove():
    data = request.json or {}
    keyword = (data.get("keyword") or "").strip().lower()
    if not keyword:
        return jsonify({"ok": False, "error": "keyword required"}), 400
    db.remove_seed_keyword(keyword)
    return jsonify({"ok": True})


# ── Cron handler (called by Vercel Cron daily) ────────────────────────────

@app.route("/api/cron/daily", methods=["GET", "POST"])
def api_cron_daily():
    """
    Daily auto-discovery + RL refresh. Vercel Cron hits this at 06:00 UTC.
    Includes a simple auth check via CRON_SECRET env var.
    """
    # Vercel Cron sets `Authorization: Bearer <CRON_SECRET>` header
    secret = os.getenv("CRON_SECRET", "")
    if secret:
        auth = request.headers.get("Authorization", "")
        if not auth.endswith(secret):
            return jsonify({"ok": False, "error": "unauthorized"}), 401

    summary = {"keywords": [], "profile_sync": None, "analyzed": 0, "errors": []}

    # 1. Discover viral posts for each active seed keyword
    keywords = db.get_seed_keywords(only_active=True)
    # Cap keyword count per cron run to fit Vercel's 60s window
    for kw_row in keywords[:3]:
        kw = kw_row["keyword"]
        try:
            r = scraper.scrape_keyword(query=kw, limit=5)
            scraped = r.get("scraped", 0)
            db.mark_keyword_run(kw, scraped)
            summary["keywords"].append({"keyword": kw, "scraped": scraped, "ok": r.get("ok")})
        except Exception as e:
            summary["errors"].append({"keyword": kw, "error": str(e)})

    # 2. Refresh own-account metrics
    try:
        sync_result = scraper.sync_my_profile(handle=MY_HANDLE, limit=30)
        summary["profile_sync"] = {
            "imported": sync_result.get("imported", 0),
            "updated": sync_result.get("updated", 0),
        }
    except Exception as e:
        summary["errors"].append({"step": "profile_sync", "error": str(e)})

    # 3. LLM funnel analysis on un-analyzed viral posts (cheap, fast)
    try:
        analyzed = analyzer.analyze_unanalyzed(limit=8)
        summary["analyzed"] = analyzed
    except Exception as e:
        summary["errors"].append({"step": "analyze", "error": str(e)})

    return jsonify({"ok": True, "summary": summary})


# ── Boot ──────────────────────────────────────────────────────────────────

def _open_browser_delayed(url: str, delay: float = 1.5):
    import time
    time.sleep(delay)
    try:
        webbrowser.open(url)
    except Exception:
        pass


if __name__ == "__main__":
    db.init_db()
    port = int(os.getenv("PORT", "5077"))
    host = os.getenv("HOST", "127.0.0.1")
    url = f"http://{host}:{port}"
    print("\n" + "═" * 60)
    print(f"  🚀 coconect.io Threads service running")
    print(f"  📍 {url}")
    print(f"  📊 DB: {db.DB_PATH}")
    ai_ok, ai_label = ai.is_configured()
    print(f"  🤖 AI: {ai_label}")
    print(f"  🌐 Bright Data: {'configured' if scraper.is_brightdata_configured() else 'not configured (manual add works)'}")
    print("═" * 60 + "\n")

    if os.getenv("OPEN_BROWSER", "1") == "1":
        threading.Thread(target=_open_browser_delayed, args=(url,), daemon=True).start()

    # Start the autonomous bot loop
    bot_instance.start_background()

    # Auto-run the flow on boot (research → generate). Set BOT_AUTOSTART=0 to disable.
    if os.getenv("BOT_AUTOSTART", "1") == "1":
        threading.Timer(2.0, bot_instance.wake_up).start()
        print("  🤖 Bot autostart: ON (research + 5 posts on boot)")

    app.run(host=host, port=port, debug=False)
