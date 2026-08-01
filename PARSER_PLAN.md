# Threads Parser + RL Loop — Architecture Plan
**Product:** coconect.io (curated professional dinners, $19–49/mo)  
**Goal:** scrape viral English business/startup posts → learn why they went viral → generate 5/day that drive signups

---

## High-Level Flow

```
                       ┌────────────────────────┐
   curated creators ───┤                        │     ┌─────────────────┐
                       │  threads_scraper.py    │────▶│ scraped_posts   │──┐
   keyword search  ────┤  (Instaloader-style,   │     │ viral_posts     │  │
                       │   no official API)     │     └─────────────────┘  │
   YOUR own posts  ────┤                        │              │           │
                       └────────────────────────┘              ▼           │
                                                       ┌─────────────────┐ │
                                                       │ funnel_analyzer │ │
                                                       │ (Groq LLM)      │ │
                                                       └─────────────────┘ │
                                                                │          │
   posts table ◀──────── generator.py ◀──── learner.py ◀────────┘          │
        │                                         ▲                        │
        └───── your engagement ───────────────────┘ (auto-scrape daily)────┘
                       │
                       ▼
              Threads (5×/day, manual paste)
                       │
                       └───▶ bit.ly/short.io UTM link → coconect.io → purchase
```

---

## Creator Niche Direction

**NOT** about loneliness/community content.  
Target: **viral business/startup/indie-hacker creators** who consistently get high engagement AND whose posts clearly drive traffic into a service/product funnel.

Seed keywords for creator discovery:
- bootstrapped to $X MRR
- how I got my first 1000 customers
- startup lesson no one tells you
- SaaS growth hack
- B2C product launch
- indie hacker
- founder insight
- how we got our first 100 users
- product-led growth
- networking for founders

Curated creators list: `data/curated_creators_en.json` (update manually as you find accounts).

---

## File Layout (what's new vs existing)

```
threads-ai/
  threads_scraper.py        ← NEW (replaces stub scraper.py)
  funnel_analyzer.py        ← NEW
  models.py                 ← +creators table, +scraped_posts table, +ALTER posts
  learner.py                ← +record_post_result_auto()
  main.py                   ← +scrape/funnel CLI verbs
  scheduler.py              ← +daily loop
  data/
    curated_creators_en.json    ← NEW (you add viral biz/startup handles)
    keywords_en.json            ← NEW
    viral_examples.json         ← existing
  .session_<burner_user>    ← NEW (gitignored, never commit)
```

---

## Database Schema Additions

```sql
-- NEW TABLE: tracks curated creator baselines
CREATE TABLE creators (
    handle TEXT PRIMARY KEY,
    niche TEXT,
    baseline_median_views INTEGER DEFAULT 0,
    baseline_median_likes INTEGER DEFAULT 0,
    last_scraped_at TEXT
);

-- NEW TABLE: all scraped posts before virality filtering
CREATE TABLE scraped_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id TEXT UNIQUE,
    creator_handle TEXT,
    text TEXT,
    posted_at TEXT,
    views INTEGER DEFAULT 0,
    likes INTEGER DEFAULT 0,
    replies INTEGER DEFAULT 0,
    reposts INTEGER DEFAULT 0,
    is_viral INTEGER DEFAULT 0,
    analysis_json TEXT,
    scraped_at TEXT,
    source TEXT
);

-- EXTENSIONS to existing posts table
ALTER TABLE posts ADD COLUMN thread_id_external TEXT;
ALTER TABLE posts ADD COLUMN clicks_to_coconect INTEGER DEFAULT 0;
```

---

## Module: `threads_scraper.py`

### Session layer — `_get_session()`
- Reads `THREADS_SESSIONID` / `THREADS_COOKIE` from `.env`
- Saves/loads cookie file at `.session_<user>` (gitignored)
- Threads internal Barcelona GraphQL endpoint: `https://www.threads.net/api/graphql`
- Required headers:
  - `X-IG-App-ID: 238260118697367`
  - `X-FB-LSD: <extracted from initial page load>`
  - `X-ASBD-ID: 129477`
  - `User-Agent: Mozilla/5.0 (Android ...) Barcelona 289.0.0.77.109`
- Polite delay: `random.uniform(2.0, 4.0)` seconds between requests

### Three entrypoints

| Function | Doc ID used | Output |
|---|---|---|
| `scrape_creator(handle, limit=20)` | `BarcelonaProfileThreadsTabQuery` | Saves to `scraped_posts`, updates creator baseline |
| `scrape_keyword(query, limit=50)` | `BarcelonaSearchQuery` | Saves with `source='keyword:<q>'` |
| `scrape_own_engagement()` | `BarcelonaPostPageQuery` | Updates `posts` table with fresh metrics → triggers learner |

### Virality filter — `mark_viral(post, creator_baseline)`
A post is marked viral (`is_viral=1`) if:
- `views > 3 × creator.baseline_median_views`, OR
- `engagement_rate = (likes + replies*3) / max(views, 1) > 0.05`, OR
- top decile in a keyword search batch

Viral posts auto-inserted into existing `viral_posts` table → used by generator unchanged.

### When Barcelona doc IDs break
Meta changes these every ~2 months. Fix: open browser DevTools on threads.net, filter Network by `/api/graphql`, find the request, copy `doc_id`. All four constants live in one dict at the top of `threads_scraper.py`.

---

## Module: `funnel_analyzer.py`

Single Groq call per viral post (llama-3.3-70b):

```
Analyze this viral Threads post. Output strict JSON only:
{
  "hook": "first 1-2 sentences verbatim",
  "format": "story|question|listicle|contrarian|confession|observation|data-drop",
  "trigger": "FOMO|curiosity|validation|identity|social-proof|urgency|relatability",
  "cta_type": "none|comment-bait|reply-trigger|link|implicit-dm|save-trigger",
  "funnel_pattern": "1 sentence: how this moves reader from scroll → engagement → wanting to know more → action"
}
```

Stored in `scraped_posts.analysis_json`. Passed to `generator.py` as context.

---

## RL Loop Closure (`learner.py` extension)

```python
def record_post_result_auto(post_id: int):
    # 1. read posts.thread_id_external
    # 2. scraper.fetch_single_thread(thread_id) → fresh metrics
    # 3. call existing record_post_result(post_id, views, likes, ...)
    # bonus: score += clicks_to_coconect * 10  (conversion weighted 10× engagement)
```

Existing scoring formula unchanged:  
`score = likes*1 + comments*3 + reposts*5 + views/1000 * 0.5 + clicks*10`

---

## Daily Operating Loop

```
06:00  scrape own engagement     — yesterday's posts → fresh metrics → RL update
06:30  scrape curated creators   — ~5 min (20 creators × 2-4s delay)
07:00  scrape keywords           — ~2 min
07:15  funnel_analyzer.run()     — LLM analysis on new viral posts
07:30  generator.generate(5)     — 5 posts queued, uses fresh viral examples + funnel patterns
       
Manual: copy-paste each post to Threads at:
         10:00 / 13:00 / 16:00 / 19:00 / 22:00
         (or schedule via Buffer/Typefully)
```

---

## Click Attribution

- One bit.ly or short.io UTM link in bio: `coconect.io?utm_source=threads&utm_medium=organic&utm_campaign=dm`
- Scraper polls link analytics API daily → writes to `daily_stats` table
- RL rewards posts published the same day as click spikes

---

## Risk Register

| Risk | Mitigation |
|---|---|
| **Account banned for scraping** | Use a **burner Threads account** for the scraping session (`THREADS_SESSIONID` in `.env`). Your real posting account stays separate. |
| **Doc IDs break every ~2 months** | 4 constants in one dict at top of `threads_scraper.py`. Fix = DevTools → Network → `/api/graphql` → copy `doc_id`. |
| **Auto-posting = serious TOS violation** | Ship with **manual posting only**. Generator queues; you paste. |
| **Rate limiting** | 1 req per 2-4s. Stop scraping if 429/401 returned. |

---

## CLI Surface (additions to `main.py`)

```bash
python main.py scrape creators       # one pass over curated list
python main.py scrape keywords       # one pass over keyword list
python main.py scrape own            # refresh metrics on YOUR posts
python main.py funnel analyze        # LLM funnel analysis on unanalyzed virals
python main.py daemon                # full daily loop (calls all above in order)
```
