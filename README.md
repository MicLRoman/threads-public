# Threads Lab

A self-hosted loop for writing Threads posts that don't read like AI:
scrape what's going viral → analyze why → generate drafts in your voice →
feed the real engagement numbers back in so the next batch is better.

Flask + SQLite (or Postgres) + a single-page vanilla-JS UI. No build step.

## What it does

- **Scrape** — pulls viral Threads posts by keyword or URL through the
  authenticated GraphQL layer, with a Bright Data proxy fallback for bot-blocks.
- **Analyze** — parses each post's hook, format, emotional trigger, and what
  it's selling.
- **Generate** — writes drafts grounded in the scraped patterns plus your own
  past performance, with an explanation of why each choice was made.
- **Learn** — you submit next-day stats and 👍/👎 on drafts; the voice profile
  and format rankings update from that.

## Quick start

```bash
git clone <your-fork-url> threads-lab
cd threads-lab

cp web/.env.example web/.env
$EDITOR web/.env          # at minimum: MY_HANDLE + GEMINI_API_KEY + THREADS_SESSIONID

./web/start.sh            # creates a venv, installs deps, serves on :5077
```

Then open http://127.0.0.1:5077 — it lands on the **Generate** tab.

Prefer to run it yourself:

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python web/server.py
```

## Configuration

Everything is environment-driven; see [web/.env.example](web/.env.example) for
the annotated list. The ones that actually matter:

| Variable | Why |
|---|---|
| `MY_HANDLE` | The account this instance writes for. No leading `@`. |
| `GEMINI_API_KEY` | Default AI backend. Free key at [aistudio.google.com](https://aistudio.google.com/apikey). `ANTHROPIC_API_KEY` / `GROQ_API_KEY` also work. |
| `THREADS_SESSIONID` | Required to read posts — without a session Threads serves a login wall and nothing parses. |
| `THREADS_DOC_ID_PROFILE`, `THREADS_DOC_ID_FEED` | GraphQL query ids. Meta rotates these every couple of months; refresh them when scraping starts returning 0. |
| `DATABASE_URL` | Optional Postgres. Falls back to SQLite in `web/data/`. |

### Getting the Threads session values

1. Log into threads.com in a browser.
2. DevTools → Application → Cookies → `threads.com` → copy `sessionid`.
3. DevTools → Network → filter `graphql` → **Copy as cURL** on a profile
   request → pull `doc_id` out of the body.

Use a **burner account** for scraping. Keep the account you actually post from
out of `.env` — automated reads are a good way to get an account limited.

## Deploying

- **Render** — [render.yaml](render.yaml) is ready; set the `sync: false`
  variables in the dashboard. The 1 GB disk at `/var/data` keeps SQLite between
  deploys.
- **Vercel** — [vercel.json](vercel.json) routes everything to
  [api/index.py](api/index.py). Serverless has no persistent disk, so set
  `DATABASE_URL` to a hosted Postgres. The daily cron hits `/api/cron/daily`;
  protect it with `CRON_SECRET`.

## Notes

- The generator's product pitch lives in `PRODUCT_CONTEXT` at the top of
  [web/generator.py](web/generator.py). Rewrite it for whatever you're selling —
  it's the single biggest lever on output quality.
- `web/data/` (scraped posts, your account snapshots, logs) is gitignored. It's
  your data; don't commit it.
- [REFERENCE.txt](REFERENCE.txt) is transcribed research on Threads growth
  tactics, in Russian. Background reading, not used at runtime.
- [PARSER_PLAN.md](PARSER_PLAN.md) is the original design doc.

## Security

Never commit `web/.env`. If a key does land in a commit, rotate it — scrubbing
git history does not un-leak a key that was pushed.
