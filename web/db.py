"""
Dual-backend DB layer.

If DATABASE_URL env var is set (Postgres on Vercel/Neon/Supabase) → uses Postgres.
Otherwise → falls back to local SQLite at web/data/coconect_threads.db.

Same public API either way:
  init_db(), conn(), save_viral_post(), get_viral_feed(), save_my_post(),
  update_my_post_stats(), get_my_posts(), get_format_performance(),
  save_insight(), get_insights(), save_account_snapshot(),
  dashboard_summary()
"""
import os
import json
from pathlib import Path
from datetime import datetime
from contextlib import contextmanager


def _sanitize_postgres_url(url: str) -> str:
    """
    Strip non-standard query params (Supabase appends ?supa=... which psycopg2 rejects).
    Keeps only standard libpq params like sslmode, connect_timeout, etc.
    """
    if not url or "?" not in url:
        return url
    base, _, qs = url.partition("?")
    allowed = {
        "sslmode", "sslcert", "sslkey", "sslrootcert",
        "connect_timeout", "application_name", "options",
        "target_session_attrs", "host", "port",
    }
    kept = []
    for pair in qs.split("&"):
        if "=" in pair:
            key = pair.split("=", 1)[0]
            if key in allowed:
                kept.append(pair)
    return base + ("?" + "&".join(kept) if kept else "")


# Accept multiple env var names so Vercel/Supabase/Neon/Render all "just work"
DATABASE_URL = (
    os.getenv("DATABASE_URL", "").strip()
    or os.getenv("POSTGRES_URL_NON_POOLING", "").strip() # Try direct first (cleaner URL)
    or os.getenv("POSTGRES_URL", "").strip()             # Supabase/Vercel Postgres default
    or os.getenv("POSTGRES_PRISMA_URL", "").strip()      # Vercel Postgres alternate
    or os.getenv("NEON_DATABASE_URL", "").strip()        # Neon
)
DATABASE_URL = _sanitize_postgres_url(DATABASE_URL)
USE_POSTGRES = bool(DATABASE_URL)

if USE_POSTGRES:
    import psycopg2
    import psycopg2.extras
else:
    import sqlite3

# Local SQLite path (env-configurable; on Render persistent disk → /var/data)
_db_dir = os.getenv("DB_DIR", str(Path(__file__).parent / "data"))
DB_PATH = Path(_db_dir) / "coconect_threads.db"

# Only try to create the dir if we're actually using SQLite.
# Vercel's filesystem is read-only — this crashes the whole module on Vercel + Postgres.
if not USE_POSTGRES:
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        # Read-only fs (Vercel) — silently skip; Postgres path handles writes.
        pass


@contextmanager
def conn():
    if USE_POSTGRES:
        c = psycopg2.connect(DATABASE_URL, cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            yield c
            c.commit()
        finally:
            c.close()
    else:
        c = sqlite3.connect(str(DB_PATH))
        c.row_factory = sqlite3.Row
        try:
            yield c
            c.commit()
        finally:
            c.close()


def _q(sql: str) -> str:
    """Translate ? placeholders → %s for Postgres."""
    if USE_POSTGRES:
        return sql.replace("?", "%s")
    return sql


def _now() -> str:
    return datetime.utcnow().isoformat()


def _execute(c, sql: str, params=()):
    cur = c.cursor()
    cur.execute(_q(sql), params)
    return cur


def _fetchone(c, sql, params=()):
    cur = _execute(c, sql, params)
    row = cur.fetchone()
    return dict(row) if row else None


def _fetchall(c, sql, params=()):
    cur = _execute(c, sql, params)
    return [dict(r) for r in cur.fetchall()]


# ── Schema ────────────────────────────────────────────────────────────────

_SCHEMA_SQLITE = [
    """
    CREATE TABLE IF NOT EXISTS viral_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        thread_id TEXT UNIQUE,
        author_handle TEXT,
        author_followers INTEGER DEFAULT 0,
        text TEXT,
        posted_at TEXT,
        views INTEGER DEFAULT 0,
        likes INTEGER DEFAULT 0,
        replies INTEGER DEFAULT 0,
        reposts INTEGER DEFAULT 0,
        shares INTEGER DEFAULT 0,
        virality_score REAL DEFAULT 0,
        is_selling INTEGER DEFAULT 0,
        product_url TEXT,
        analysis_json TEXT,
        scraped_at TEXT,
        source TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS my_posts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        content TEXT NOT NULL,
        explanation TEXT,
        format TEXT,
        hook TEXT,
        inspired_by_viral_id INTEGER,
        thread_id_external TEXT,
        posted INTEGER DEFAULT 0,
        posted_at TEXT,
        views INTEGER DEFAULT 0,
        likes INTEGER DEFAULT 0,
        replies INTEGER DEFAULT 0,
        reposts INTEGER DEFAULT 0,
        clicks INTEGER DEFAULT 0,
        signups INTEGER DEFAULT 0,
        score REAL DEFAULT 0,
        notes TEXT,
        scheduled_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS insights (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        insight TEXT NOT NULL,
        category TEXT,
        confidence REAL DEFAULT 0.5
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS my_account_snapshots (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        snapshot_at TEXT NOT NULL,
        followers INTEGER DEFAULT 0,
        following INTEGER DEFAULT 0,
        post_count INTEGER DEFAULT 0,
        avg_views REAL DEFAULT 0,
        avg_likes REAL DEFAULT 0,
        avg_replies REAL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS seed_keywords (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        keyword TEXT UNIQUE NOT NULL,
        active INTEGER DEFAULT 1,
        added_at TEXT NOT NULL,
        last_run_at TEXT,
        total_scraped INTEGER DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS post_feedback (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        post_id INTEGER NOT NULL,
        sentiment TEXT,             -- 'good' | 'bad' | 'mixed'
        feedback_text TEXT,         -- free-form: "too corporate", "punchier hook", etc.
        applied_to_voice INTEGER DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS voice_profile (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        rule TEXT NOT NULL UNIQUE,  -- "I use 'yo' as opener", "no perfect grammar"
        confidence REAL DEFAULT 0.5,
        source TEXT,                -- 'feedback' | 'post_analysis' | 'manual'
        created_at TEXT NOT NULL,
        last_seen_at TEXT
    )
    """,
]

_SCHEMA_POSTGRES = [
    """
    CREATE TABLE IF NOT EXISTS viral_posts (
        id SERIAL PRIMARY KEY,
        thread_id TEXT UNIQUE,
        author_handle TEXT,
        author_followers INTEGER DEFAULT 0,
        text TEXT,
        posted_at TEXT,
        views INTEGER DEFAULT 0,
        likes INTEGER DEFAULT 0,
        replies INTEGER DEFAULT 0,
        reposts INTEGER DEFAULT 0,
        shares INTEGER DEFAULT 0,
        virality_score REAL DEFAULT 0,
        is_selling INTEGER DEFAULT 0,
        product_url TEXT,
        analysis_json TEXT,
        scraped_at TEXT,
        source TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS my_posts (
        id SERIAL PRIMARY KEY,
        created_at TEXT NOT NULL,
        content TEXT NOT NULL,
        explanation TEXT,
        format TEXT,
        hook TEXT,
        inspired_by_viral_id INTEGER,
        thread_id_external TEXT,
        posted INTEGER DEFAULT 0,
        posted_at TEXT,
        views INTEGER DEFAULT 0,
        likes INTEGER DEFAULT 0,
        replies INTEGER DEFAULT 0,
        reposts INTEGER DEFAULT 0,
        clicks INTEGER DEFAULT 0,
        signups INTEGER DEFAULT 0,
        score REAL DEFAULT 0,
        notes TEXT,
        scheduled_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS insights (
        id SERIAL PRIMARY KEY,
        created_at TEXT NOT NULL,
        insight TEXT NOT NULL,
        category TEXT,
        confidence REAL DEFAULT 0.5
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS my_account_snapshots (
        id SERIAL PRIMARY KEY,
        snapshot_at TEXT NOT NULL,
        followers INTEGER DEFAULT 0,
        following INTEGER DEFAULT 0,
        post_count INTEGER DEFAULT 0,
        avg_views REAL DEFAULT 0,
        avg_likes REAL DEFAULT 0,
        avg_replies REAL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS seed_keywords (
        id SERIAL PRIMARY KEY,
        keyword TEXT UNIQUE NOT NULL,
        active INTEGER DEFAULT 1,
        added_at TEXT NOT NULL,
        last_run_at TEXT,
        total_scraped INTEGER DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS post_feedback (
        id SERIAL PRIMARY KEY,
        post_id INTEGER NOT NULL,
        sentiment TEXT,
        feedback_text TEXT,
        applied_to_voice INTEGER DEFAULT 0,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS voice_profile (
        id SERIAL PRIMARY KEY,
        rule TEXT NOT NULL UNIQUE,
        confidence REAL DEFAULT 0.5,
        source TEXT,
        created_at TEXT NOT NULL,
        last_seen_at TEXT
    )
    """,
]


def init_db():
    schema = _SCHEMA_POSTGRES if USE_POSTGRES else _SCHEMA_SQLITE
    with conn() as c:
        for stmt in schema:
            c.cursor().execute(stmt)
        
        # Migration: add scheduled_at if missing
        try:
            c.cursor().execute("ALTER TABLE my_posts ADD COLUMN scheduled_at TEXT")
        except Exception:
            pass

        # Migration: add viral_posts.code (shortcode → post URL) if missing
        try:
            c.cursor().execute("ALTER TABLE viral_posts ADD COLUMN code TEXT")
        except Exception:
            pass


def _insert_returning_id(c, sql_sqlite_insert: str, sql_pg_insert: str, params) -> int:
    """Insert + return new row id (cross-backend)."""
    cur = c.cursor()
    if USE_POSTGRES:
        cur.execute(sql_pg_insert, params)
        return cur.fetchone()["id"]
    cur.execute(sql_sqlite_insert, params)
    return cur.lastrowid


# ── Viral posts ───────────────────────────────────────────────────────────

def save_viral_post(**fields):
    fields.setdefault("scraped_at", _now())
    cols = list(fields.keys())
    placeholders = ", ".join(["%s" if USE_POSTGRES else "?"] * len(cols))
    col_str = ", ".join(cols)
    vals = tuple(fields.values())

    if USE_POSTGRES:
        sql = (
            f"INSERT INTO viral_posts ({col_str}) VALUES ({placeholders}) "
            f"ON CONFLICT (thread_id) DO NOTHING RETURNING id"
        )
        with conn() as c:
            cur = c.cursor()
            cur.execute(sql, vals)
            row = cur.fetchone()
            return row["id"] if row else None
    else:
        sql = f"INSERT OR IGNORE INTO viral_posts ({col_str}) VALUES ({placeholders})"
        with conn() as c:
            cur = c.cursor()
            cur.execute(sql, vals)
            return cur.lastrowid


def update_viral_analysis(viral_id: int, analysis: dict, is_selling: bool, product_url: str = None):
    with conn() as c:
        c.cursor().execute(
            _q("UPDATE viral_posts SET analysis_json=?, is_selling=?, product_url=? WHERE id=?"),
            (json.dumps(analysis), 1 if is_selling else 0, product_url, viral_id),
        )


def get_viral_feed(limit: int = 50, only_selling: bool = False) -> list[dict]:
    sql = "SELECT * FROM viral_posts"
    if only_selling:
        sql += " WHERE is_selling = 1"
    sql += " ORDER BY virality_score DESC, scraped_at DESC LIMIT ?"
    with conn() as c:
        return _fetchall(c, sql, (limit,))


def get_viral_count() -> dict:
    with conn() as c:
        cur = c.cursor()
        cur.execute("SELECT COUNT(*) AS n FROM viral_posts")
        total = (cur.fetchone() or {"n": 0})["n"]
        cur.execute("SELECT COUNT(*) AS n FROM viral_posts WHERE is_selling=1")
        selling = (cur.fetchone() or {"n": 0})["n"]
        return {"total": total, "selling": selling}


# ── My posts ──────────────────────────────────────────────────────────────

def save_my_post(content: str, format: str = None, hook: str = None,
                 inspired_by_viral_id: int = None, explanation: str = None) -> int:
    params = (_now(), content, explanation, format, hook, inspired_by_viral_id)
    with conn() as c:
        return _insert_returning_id(
            c,
            sql_sqlite_insert=(
                "INSERT INTO my_posts (created_at, content, explanation, format, hook, inspired_by_viral_id) "
                "VALUES (?, ?, ?, ?, ?, ?)"
            ),
            sql_pg_insert=(
                "INSERT INTO my_posts (created_at, content, explanation, format, hook, inspired_by_viral_id) "
                "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id"
            ),
            params=params,
        )


def update_my_post_stats(post_id: int, views: int = 0, likes: int = 0,
                         replies: int = 0, reposts: int = 0,
                         clicks: int = 0, signups: int = 0,
                         posted: bool = True, notes: str = None):
    score = (
        signups * 50.0
        + clicks * 5.0
        + replies * 3.0
        + reposts * 5.0
        + likes * 1.0
        + (views / 1000.0) * 0.5
    )
    sql = (
        "UPDATE my_posts SET views=?, likes=?, replies=?, reposts=?, "
        "clicks=?, signups=?, score=?, posted=?, posted_at=COALESCE(posted_at, ?), notes=? "
        "WHERE id=?"
    )
    with conn() as c:
        c.cursor().execute(_q(sql), (
            views, likes, replies, reposts, clicks, signups, score,
            1 if posted else 0, _now(), notes, post_id,
        ))

def schedule_my_post(post_id: int, scheduled_at: str) -> dict:
    sql = "UPDATE my_posts SET scheduled_at=? WHERE id=?"
    with conn() as c:
        c.cursor().execute(_q(sql), (scheduled_at, post_id))
    return {"ok": True, "post_id": post_id, "scheduled_at": scheduled_at}

def get_due_scheduled_posts() -> list[dict]:
    # Find posts where scheduled_at <= now, and posted = 0
    sql = "SELECT * FROM my_posts WHERE posted=0 AND scheduled_at IS NOT NULL AND scheduled_at <= ?"
    with conn() as c:
        return _fetchall(c, sql, (_now(),))
def get_my_posts(limit: int = 50, only_posted: bool = False) -> list[dict]:
    sql = "SELECT * FROM my_posts"
    if only_posted:
        sql += " WHERE posted=1"
    sql += " ORDER BY created_at DESC LIMIT ?"
    with conn() as c:
        return _fetchall(c, sql, (limit,))


def get_my_top_posts(limit: int = 10) -> list[dict]:
    with conn() as c:
        return _fetchall(c, "SELECT * FROM my_posts WHERE score > 0 ORDER BY score DESC LIMIT ?", (limit,))


def get_format_performance() -> dict:
    sql = """
        SELECT format,
               COUNT(*) as cnt,
               AVG(score) as avg_score,
               AVG(views) as avg_views,
               AVG(replies) as avg_replies,
               SUM(clicks) as total_clicks,
               SUM(signups) as total_signups
        FROM my_posts
        WHERE format IS NOT NULL AND posted=1
        GROUP BY format
        ORDER BY avg_score DESC
    """
    with conn() as c:
        rows = _fetchall(c, sql)
    return {
        r["format"]: {
            "count": r["cnt"],
            "avg_score": round(float(r["avg_score"] or 0), 1),
            "avg_views": round(float(r["avg_views"] or 0), 0),
            "avg_replies": round(float(r["avg_replies"] or 0), 1),
            "total_clicks": int(r["total_clicks"] or 0),
            "total_signups": int(r["total_signups"] or 0),
        }
        for r in rows
    }


# ── Insights ──────────────────────────────────────────────────────────────

def save_insight(text: str, category: str = None, confidence: float = 0.6):
    with conn() as c:
        c.cursor().execute(
            _q("INSERT INTO insights (created_at, insight, category, confidence) VALUES (?, ?, ?, ?)"),
            (_now(), text, category, confidence),
        )


def get_insights(limit: int = 30) -> list[dict]:
    with conn() as c:
        return _fetchall(c, "SELECT * FROM insights ORDER BY confidence DESC, created_at DESC LIMIT ?", (limit,))


# ── My account snapshots ──────────────────────────────────────────────────

def save_account_snapshot(**fields):
    fields.setdefault("snapshot_at", _now())
    cols = list(fields.keys())
    placeholders = ", ".join(["%s" if USE_POSTGRES else "?"] * len(cols))
    col_str = ", ".join(cols)
    with conn() as c:
        c.cursor().execute(
            f"INSERT INTO my_account_snapshots ({col_str}) VALUES ({placeholders})",
            tuple(fields.values()),
        )


def get_latest_account_snapshot() -> dict | None:
    with conn() as c:
        return _fetchone(c, "SELECT * FROM my_account_snapshots ORDER BY snapshot_at DESC LIMIT 1")


# ── Seed keywords (the cron searches these daily) ─────────────────────────

def add_seed_keyword(keyword: str):
    keyword = keyword.strip().lower()
    if not keyword:
        return
    sql = "INSERT OR IGNORE INTO seed_keywords (keyword, added_at) VALUES (?, ?)"
    if USE_POSTGRES:
        sql = (
            "INSERT INTO seed_keywords (keyword, added_at) VALUES (%s, %s) "
            "ON CONFLICT (keyword) DO NOTHING"
        )
    with conn() as c:
        c.cursor().execute(sql, (keyword, _now()))


def remove_seed_keyword(keyword: str):
    with conn() as c:
        c.cursor().execute(_q("DELETE FROM seed_keywords WHERE keyword = ?"), (keyword,))


def get_seed_keywords(only_active: bool = True) -> list[dict]:
    sql = "SELECT * FROM seed_keywords"
    if only_active:
        sql += " WHERE active = 1"
    sql += " ORDER BY added_at"
    with conn() as c:
        return _fetchall(c, sql)


def mark_keyword_run(keyword: str, scraped_count: int):
    with conn() as c:
        c.cursor().execute(
            _q("UPDATE seed_keywords SET last_run_at = ?, total_scraped = total_scraped + ? WHERE keyword = ?"),
            (_now(), scraped_count, keyword),
        )


# ── Post feedback (inline thumbs/text on generated posts) ─────────────────

def save_feedback(post_id: int, sentiment: str = None, feedback_text: str = None):
    sentiment = (sentiment or "").strip().lower() or None
    text = (feedback_text or "").strip() or None
    with conn() as c:
        c.cursor().execute(
            _q(
                "INSERT INTO post_feedback (post_id, sentiment, feedback_text, created_at) "
                "VALUES (?, ?, ?, ?)"
            ),
            (post_id, sentiment, text, _now()),
        )


def get_feedback_for_post(post_id: int) -> list[dict]:
    with conn() as c:
        return _fetchall(
            c,
            "SELECT * FROM post_feedback WHERE post_id = ? ORDER BY created_at DESC",
            (post_id,),
        )


def get_recent_feedback(limit: int = 30) -> list[dict]:
    """Recent feedback across all posts — fed into next generation."""
    sql = """
        SELECT pf.*, mp.content as post_content, mp.format as post_format
        FROM post_feedback pf
        LEFT JOIN my_posts mp ON mp.id = pf.post_id
        ORDER BY pf.created_at DESC
        LIMIT ?
    """
    with conn() as c:
        return _fetchall(c, sql, (limit,))


def get_unapplied_feedback(limit: int = 50) -> list[dict]:
    """Feedback that hasn't been distilled into voice_profile rules yet."""
    sql = """
        SELECT pf.*, mp.content as post_content
        FROM post_feedback pf
        LEFT JOIN my_posts mp ON mp.id = pf.post_id
        WHERE pf.applied_to_voice = 0
        ORDER BY pf.created_at DESC
        LIMIT ?
    """
    with conn() as c:
        return _fetchall(c, sql, (limit,))


def mark_feedback_applied(feedback_ids: list[int]):
    if not feedback_ids:
        return
    placeholders = ",".join(["?"] * len(feedback_ids))
    sql = f"UPDATE post_feedback SET applied_to_voice = 1 WHERE id IN ({placeholders})"
    with conn() as c:
        c.cursor().execute(_q(sql), tuple(feedback_ids))


# ── Voice profile (distilled style rules) ─────────────────────────────────

def add_voice_rule(rule: str, source: str = "feedback", confidence: float = 0.6):
    rule = rule.strip()
    if not rule:
        return
    if USE_POSTGRES:
        sql = (
            "INSERT INTO voice_profile (rule, source, confidence, created_at, last_seen_at) "
            "VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (rule) DO UPDATE SET "
            "confidence = LEAST(0.99, voice_profile.confidence + 0.05), "
            "last_seen_at = EXCLUDED.last_seen_at"
        )
    else:
        sql = (
            "INSERT OR IGNORE INTO voice_profile (rule, source, confidence, created_at, last_seen_at) "
            "VALUES (?, ?, ?, ?, ?)"
        )
    with conn() as c:
        c.cursor().execute(sql, (rule, source, confidence, _now(), _now()))
        if not USE_POSTGRES:
            # bump confidence on duplicate manually for sqlite
            c.cursor().execute(
                "UPDATE voice_profile SET confidence = MIN(0.99, confidence + 0.05), "
                "last_seen_at = ? WHERE rule = ?",
                (_now(), rule),
            )


def get_voice_rules(limit: int = 30) -> list[dict]:
    with conn() as c:
        return _fetchall(
            c,
            "SELECT * FROM voice_profile ORDER BY confidence DESC, last_seen_at DESC LIMIT ?",
            (limit,),
        )


def delete_voice_rule(rule_id: int):
    with conn() as c:
        c.cursor().execute(_q("DELETE FROM voice_profile WHERE id = ?"), (rule_id,))


# ── Dashboard aggregates ──────────────────────────────────────────────────

def dashboard_summary() -> dict:
    viral = get_viral_count()
    snapshot = get_latest_account_snapshot()
    with conn() as c:
        cur = c.cursor()
        cur.execute("SELECT COUNT(*) as n FROM my_posts")
        my_total = (cur.fetchone() or {"n": 0})["n"]
        cur.execute("SELECT COUNT(*) as n FROM my_posts WHERE posted=1")
        my_posted = (cur.fetchone() or {"n": 0})["n"]
        cur.execute(
            "SELECT COALESCE(SUM(views),0) as v, COALESCE(SUM(likes),0) as l, "
            "COALESCE(SUM(replies),0) as r, COALESCE(SUM(clicks),0) as cl, "
            "COALESCE(SUM(signups),0) as s FROM my_posts WHERE posted=1"
        )
        agg = cur.fetchone() or {"v": 0, "l": 0, "r": 0, "cl": 0, "s": 0}

    return {
        "viral_pool": viral,
        "my_posts_generated": my_total,
        "my_posts_posted": my_posted,
        "total_views": int(agg["v"]),
        "total_likes": int(agg["l"]),
        "total_replies": int(agg["r"]),
        "total_clicks": int(agg["cl"]),
        "total_signups": int(agg["s"]),
        "account": snapshot,
        "backend": "postgres" if USE_POSTGRES else "sqlite",
    }


if __name__ == "__main__":
    init_db()
    print(f"DB initialized — backend: {'postgres' if USE_POSTGRES else 'sqlite'}")
    if not USE_POSTGRES:
        print(f"  path: {DB_PATH}")
