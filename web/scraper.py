"""
Threads scraper for finding viral English posts that sell products.

Three layers of input:
  1. Bright Data Web Unlocker — for fetching public Threads pages without bot-blocks
  2. Manual paste fallback — user pastes URL → we parse what we can
  3. Account snapshot — fetches your own posts (MY_HANDLE) to build a baseline

Virality definition (Threads-specific):
  - views > 10× author baseline (or > 100k if no baseline)
  - HIGH reply count relative to likes (Threads loves arguments)
  - engagement rate > 5%

A post "sells something" if it contains a product URL, app store link,
explicit CTA ("DM me", "link in bio"), or mentions a $ price.
"""
import os
import re
import json
import time
import random
import subprocess
from datetime import datetime
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv
from . import db
from .config import MY_HANDLE
from .logger import get_logger

# Load .env so cookie/proxy vars work even if scraper is imported standalone.
load_dotenv()
_here_env = os.path.join(os.path.dirname(__file__), ".env")
if os.path.exists(_here_env):
    load_dotenv(_here_env, override=False)

log = get_logger("scraper")


# ── Virality / selling detection ──────────────────────────────────────────

SELLING_PATTERNS = [
    r"https?://\S+",                          # any URL
    r"\bdm\s+me\b",                           # DM me
    r"\blink\s+in\s+bio\b",
    r"comment\s+\"?[a-z]+\"?\s+(?:and\s+i'?ll|to\s+get|for\s+the)",  # "comment X and i'll send"
    r"\$\d+",                                 # price mention
    r"\bbuy\b|\bget\s+it\b|\btry\s+it\b|\bsign\s+up\b|\bjoin\b",
]


def detect_is_selling(text: str) -> tuple[bool, str | None]:
    t = text.lower() if text else ""
    url_match = re.search(r"https?://\S+", t)
    product_url = url_match.group(0) if url_match else None

    score = 0
    for pat in SELLING_PATTERNS:
        if re.search(pat, t):
            score += 1
    return score >= 2, product_url


def compute_virality(views: int, likes: int, replies: int,
                     reposts: int = 0, author_baseline_views: int = 0) -> float:
    """
    Score 0.0 to 100.0. Heavily weighted towards replies (arguments/discussions).
    """
    engagement = likes + replies * 3 + reposts * 5
    if views <= 0 and engagement <= 0:
        return 0.0
        
    # If we failed to parse views but we have engagement, assume an average engagement rate of 2%
    effective_views = views if views > 0 else engagement * 50
    eng_rate = engagement / max(effective_views, 1)

    # Baseline-relative bonus
    baseline_mult = 1.0
    if author_baseline_views and author_baseline_views > 0:
        baseline_mult = effective_views / author_baseline_views

    # Compound score
    raw = (eng_rate * 1000) * min(baseline_mult, 20)
    # Bonus for absolute reach
    raw += min(effective_views / 10_000, 50)

    return round(min(raw, 100.0), 1)


def is_viral(views: int, likes: int, replies: int,
             reposts: int = 0, baseline: int = 0) -> bool:
    """Threads-specific: requires high replies (arguments)."""
    score = compute_virality(views, likes, replies, reposts, baseline)
    return score >= 35 or (views >= 100_000 and replies >= 50)


# ── Bright Data fetch (web_unlocker_zone) ─────────────────────────────────

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.0 Mobile/15E148 Safari/604.1"
)

DESKTOP_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)


def _threads_cookie() -> str | None:
    """
    Build a Cookie header from the logged-in Threads/Instagram session.

    Set ONE of these in .env:
      THREADS_COOKIE    — full cookie string copied from DevTools (most reliable)
      THREADS_SESSIONID — just the `sessionid` cookie value

    Without this, Threads serves the "Log in" wall and no posts can be parsed.
    """
    full = os.getenv("THREADS_COOKIE", "").strip().strip('"')
    if full:
        return full
    sid = os.getenv("THREADS_SESSIONID", "").strip().strip('"')
    if sid:
        return f"sessionid={sid}"
    return None


def is_authenticated() -> bool:
    return _threads_cookie() is not None


def _looks_like_login_wall(html: str) -> bool:
    """Threads serves a 'Log in' page to unauthenticated server-side fetches."""
    if not html:
        return True
    head = html[:5000].lower()
    return "threads • log in" in head or "log in with your instagram" in head


def _threads_headers(mobile: bool = False) -> dict:
    """Standard browser headers, with the auth cookie attached when available."""
    headers = {
        "User-Agent": MOBILE_UA if mobile else DESKTOP_UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    cookie = _threads_cookie()
    if cookie:
        headers["Cookie"] = cookie
    return headers


def is_brightdata_configured() -> bool:
    """True if any Bright Data mode is configured."""
    return bool(
        os.getenv("BRIGHTDATA_PROXY_HOST")
        or os.getenv("BRIGHTDATA_API_KEY")
        or os.getenv("BRIGHTDATA_UNLOCKER_API_KEY")
    )


def has_js_rendering() -> bool:
    """True if a JS-rendering zone (Web Unlocker) is configured."""
    return bool(os.getenv("BRIGHTDATA_UNLOCKER_API_KEY")) or ("unlocker" in os.getenv("BRIGHTDATA_PROXY_USER", "").lower())


def _normalize_threads_url(url: str) -> str:
    """Threads migrated threads.net → threads.com. Normalize to current domain."""
    return url.replace("https://www.threads.com/", "https://www.threads.com/") \
              .replace("http://www.threads.net/", "https://www.threads.com/")


def _brightdata_fetch(url: str, force_js: bool = False) -> str | None:
    """
    Fetch a URL via Bright Data. Supports three modes:
      1. Web Unlocker (renders JS, used for search/profile/listing pages)
      2. Proxy mode (datacenter — cheap, used for single-post pages)
      3. Direct httpx fallback
    Use force_js=True for pages that NEED JavaScript (search results, etc.)
    """
    url = _normalize_threads_url(url)

    # ── Web Unlocker (preferred when configured or forced) ───────
    unlocker_key = os.getenv("BRIGHTDATA_UNLOCKER_API_KEY", "").strip()
    unlocker_zone = os.getenv("BRIGHTDATA_UNLOCKER_ZONE", "web_unlocker1").strip()
    if unlocker_key and (force_js or os.getenv("BRIGHTDATA_PREFER_UNLOCKER") == "1"):
        try:
            resp = httpx.post(
                "https://api.brightdata.com/request",
                headers={
                    "Authorization": f"Bearer {unlocker_key}",
                    "Content-Type": "application/json",
                },
                json={"zone": unlocker_zone, "url": url, "format": "raw"},
                timeout=60,
            )
            if resp.status_code == 200 and len(resp.text) > 500:
                return resp.text
            print(f"[scraper] Web Unlocker HTTP {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            print(f"[scraper] Web Unlocker error: {e}")

    # ── Mode 1: Proxy ─────────────────────────────────────────────
    proxy_host = os.getenv("BRIGHTDATA_PROXY_HOST", "").strip()
    proxy_user = os.getenv("BRIGHTDATA_PROXY_USER", "").strip()
    proxy_pass = os.getenv("BRIGHTDATA_PROXY_PASS", "").strip()

    if proxy_host and proxy_user and proxy_pass:
        proxy_url = f"http://{proxy_user}:{proxy_pass}@{proxy_host}"
        try:
            with httpx.Client(
                proxy=proxy_url,
                verify=False,  # BD's intermediate cert
                timeout=45,
                follow_redirects=True,
            ) as client:
                resp = client.get(url, headers=_threads_headers(mobile=True))
                if resp.status_code == 200:
                    return resp.text
                print(f"[scraper] BD proxy HTTP {resp.status_code} for {url}")
        except Exception as e:
            print(f"[scraper] BD proxy error: {e}")

    # ── Mode 2: API ───────────────────────────────────────────────
    api_key = os.getenv("BRIGHTDATA_API_KEY", "").strip()
    if api_key:
        try:
            resp = httpx.post(
                "https://api.brightdata.com/request",
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "zone": os.getenv("BRIGHTDATA_ZONE", "web_unlocker1"),
                    "url": url,
                    "format": "raw",
                },
                timeout=60,
            )
            if resp.status_code == 200:
                return resp.text
            print(f"[scraper] BD API HTTP {resp.status_code}: {resp.text[:200]}")
        except Exception as e:
            print(f"[scraper] BD API error: {e}")

    # ── Fallback: direct fetch ────────────────────────────────────
    try:
        resp = httpx.get(
            url,
            headers=_threads_headers(mobile=True),
            timeout=30,
            follow_redirects=True,
        )
        return resp.text if resp.status_code == 200 else None
    except Exception as e:
        print(f"[scraper] direct fetch error: {e}")
        return None


# ── Threads GraphQL (authenticated JSON API) ──────────────────────────────
#
# Threads is a JS SPA: the profile HTML is an empty shell — real post data only
# comes from POST https://www.threads.com/graphql/query. Recipe (reverse-engineered
# from a real DevTools "Copy as cURL"):
#   • full cookie jar (sessionid alone => data.user:null)
#   • X-IG-App-ID: 1412234116260832  (the WEB app id; the mobile 238... returns null)
#   • X-FB-Friendly-Name + X-Root-Field-Name headers  (else graphql/query 403s)
#   • fb_dtsg + jazoest + lsd from a same-IP homepage load
# doc_ids rotate every ~2 months → refresh from DevTools into THREADS_DOC_ID_* env.

IG_APP_ID = "1412234116260832"                         # Threads WEB X-IG-App-ID
GRAPHQL_URL = "https://www.threads.com/graphql/query"

# Match the device the session cookie was minted on (reduces fingerprint drift).
THREADS_UA = os.getenv(
    "THREADS_UA",
    "Mozilla/5.0 (Linux; Android 15; Pixel 9) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/150.0.0.0 Mobile Safari/537.36",
)

# doc_ids / query descriptors (env overrides the captured defaults).
DOC_ID_FEED = os.getenv("THREADS_DOC_ID_FEED", "37347747931482779").strip()
DOC_ID_PROFILE = os.getenv("THREADS_DOC_ID_PROFILE", "26868470482836226").strip()

FEED_FRIENDLY = "BarcelonaFeedDirectQuery"
FEED_ROOT_FIELD = "xdt_api__v1__feed__text_post_app_timeline__connection"

# The FULL relay-provider flag set the feed query expects (from the captured
# request). Missing ANY of these => "execution error" from the resolver.
_FEED_RELAY_PROVIDERS = {
    "__relay_internal__pv__BarcelonaIsLoggedInrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasDearAlgoConsumptionrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasEventBadgerelayprovider": False,
    "__relay_internal__pv__BarcelonaGenAIRepliesEnabledrelayprovider": False,
    "__relay_internal__pv__BarcelonaIsSearchDiscoveryEnabledrelayprovider": False,
    "__relay_internal__pv__BarcelonaHasCommunitiesrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasGameScoreSharerelayprovider": True,
    "__relay_internal__pv__BarcelonaHasPublicViewCountCardrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasCommunityEntityCardrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasScorecardCommunityrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasSportTeamAllegianceCardrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasMusicrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasNewspaperLinkStylerelayprovider": False,
    "__relay_internal__pv__BarcelonaHasMessagingrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasPodcastTextFragmentsrelayprovider": False,
    "__relay_internal__pv__BarcelonaShouldFulfillLightboxQueryrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasViewerRepliedrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasPrivateRepliesDeprecationrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasGhostPostEmojiActivationrelayprovider": False,
    "__relay_internal__pv__BarcelonaOptionalCookiesEnabledrelayprovider": True,
    "__relay_internal__pv__BarcelonaHasDearAlgoWebProductionrelayprovider": False,
    "__relay_internal__pv__BarcelonaHasWebFaviconsrelayprovider": False,
    "__relay_internal__pv__BarcelonaIsCrawlerrelayprovider": False,
    "__relay_internal__pv__BarcelonaHasCommunityTopContributorsrelayprovider": False,
    "__relay_internal__pv__BarcelonaCanSeeSponsoredContentrelayprovider": False,
    "__relay_internal__pv__BarcelonaShouldShowFediverseM075Featuresrelayprovider": True,
    "__relay_internal__pv__BarcelonaIsInternalUserrelayprovider": False,
}


def _jazoest(dtsg: str) -> str:
    """Threads/Meta jazoest = '2' + sum of char codes of the full fb_dtsg token."""
    return "2" + str(sum(ord(c) for c in dtsg)) if dtsg else ""


def _csrf_from_cookie(cookie: str) -> str:
    m = re.search(r"csrftoken=([^;]+)", cookie or "")
    return m.group(1) if m else ""


def _page_tokens(client: httpx.Client) -> dict:
    """Extract lsd/dtsg/av + versioning from a homepage load on THIS client (same IP)."""
    html = client.get("https://www.threads.com/").text
    def g(pat, d=""):
        m = re.search(pat, html)
        return m.group(1) if m else d
    return {
        "lsd": g(r'"LSD",\[\],\{"token":"([^"]+)"'),
        "dtsg": g(r'"DTSGInitialData",\[\],\{"token":"([^"]+)"'),
        "av": g(r'"NON_FACEBOOK_USER_ID":"(\d+)"', "0"),
        "rev": g(r'"client_revision":(\d+)', "0"),
        "hs": g(r'"haste_session":"([^"]+)"'),
        "spin_r": g(r'"__spin_r":(\d+)', "0"),
        "spin_b": g(r'"__spin_b":"([^"]+)"', "trunk"),
        "spin_t": g(r'"__spin_t":(\d+)', "0"),
        "hsi": g(r'"hsi":"([^"]+)"'),
    }


def threads_graphql(doc_id: str, variables: dict, friendly_name: str = "",
                    root_field_name: str = "") -> dict | None:
    """
    Call the Threads GraphQL API and return the parsed JSON dict (or None).
    Uses one direct httpx client so token fetch + POST share an IP (Meta binds
    the CSRF tokens to the request context).
    """
    cookie = _threads_cookie()
    if not cookie:
        log.warning("graphql: no session cookie (set THREADS_COOKIE / THREADS_SESSIONID)")
        return None
    if not doc_id:
        log.warning("graphql: no doc_id provided")
        return None

    csrf = _csrf_from_cookie(cookie)
    log.info("graphql call doc_id=%s friendly=%s", doc_id, friendly_name or "-")

    for attempt in range(2):
        try:
            with httpx.Client(timeout=60, follow_redirects=True,
                              headers={"User-Agent": THREADS_UA, "Cookie": cookie}) as c:
                tok = _page_tokens(c)
                if not tok.get("lsd"):
                    log.warning("graphql: could not read session tokens (attempt %d)", attempt + 1)
                    continue
                dtsg, lsd, av = tok["dtsg"], tok["lsd"], tok["av"]

                body = {
                    "av": av, "__a": "1", "__user": "0", "__comet_req": "29", "dpr": "2",
                    "__ccg": "UNKNOWN", "__rev": tok["rev"], "__hs": tok["hs"], "__hsi": tok["hsi"],
                    "__spin_r": tok["spin_r"], "__spin_b": tok["spin_b"], "__spin_t": tok["spin_t"],
                    "fb_dtsg": dtsg, "jazoest": _jazoest(dtsg), "lsd": lsd,
                    "fb_api_caller_class": "RelayModern",
                    "fb_api_req_friendly_name": friendly_name or "",
                    "server_timestamps": "true",
                    "variables": json.dumps(variables, separators=(",", ":")),
                    "doc_id": doc_id,
                }
                headers = {
                    "Accept": "*/*",
                    "Content-Type": "application/x-www-form-urlencoded",
                    "Origin": "https://www.threads.com",
                    "Referer": "https://www.threads.com/",
                    "X-IG-App-ID": IG_APP_ID,
                    "X-FB-LSD": lsd,
                    "X-ASBD-ID": "359341",
                    "X-CSRFToken": csrf,
                    "X-FB-Friendly-Name": friendly_name or "",
                    "Sec-Fetch-Site": "same-origin",
                }
                if root_field_name:
                    headers["X-Root-Field-Name"] = root_field_name

                r = c.post(GRAPHQL_URL, data=body, headers=headers)
                if r.status_code != 200:
                    log.warning("graphql HTTP %d (attempt %d): %s", r.status_code, attempt + 1, r.text[:120])
                    continue

                cleaned = r.text.lstrip()
                if cleaned.startswith("for (;;);"):
                    cleaned = cleaned[len("for (;;);"):]
                data = json.loads(cleaned)
                if data.get("errors"):
                    log.warning("graphql errors: %s", str(data["errors"])[:200])
                return data
        except Exception as e:
            log.warning("graphql attempt %d failed: %s", attempt + 1, e)
    return None


# ── Feed scraping (other people's viral posts) ────────────────────────────

def _parse_feed_posts(data: dict) -> list[dict]:
    """Flatten the BarcelonaFeedDirectQuery response into post dicts."""
    out = []
    edges = (((data or {}).get("data") or {}).get("feedData") or {}).get("edges") or []
    for e in edges:
        thread = ((e.get("node") or {}).get("text_post_app_thread") or {})
        for it in (thread.get("thread_items") or []):
            p = it.get("post") or {}
            cap = p.get("caption") or {}
            u = p.get("user") or {}
            tpi = p.get("text_post_app_info") or {}
            text = (cap.get("text") or "").strip()
            if not text:
                continue
            out.append({
                "thread_id": str(p.get("pk") or ""),
                "code": p.get("code"),
                "author_handle": u.get("username"),
                "author_verified": bool(u.get("is_verified")),
                "text": text,
                "likes": int(p.get("like_count") or 0),
                "replies": int(tpi.get("direct_reply_count") or 0),
                "reposts": int(tpi.get("repost_count") or 0) + int(tpi.get("quote_count") or 0),
                "views": 0,  # Threads doesn't expose views on text posts
            })
    return out


def fetch_feed(variant: str = "for_you", save: bool = True) -> dict:
    """
    Pull the authenticated 'For You' feed and (optionally) save posts to viral_posts.
    Returns {ok, fetched, saved, posts}.
    """
    variables = {
        "data": {"pagination_source": "text_post_feed_threads", "reason": "cold_start_fetch"},
        "variant": variant,
        **_FEED_RELAY_PROVIDERS,
    }
    data = threads_graphql(DOC_ID_FEED, variables, FEED_FRIENDLY, FEED_ROOT_FIELD)
    if not data:
        log.warning("fetch_feed: no data")
        return {"ok": False, "fetched": 0, "saved": 0, "posts": []}

    posts = _parse_feed_posts(data)
    log.info("fetch_feed: parsed %d posts from feed", len(posts))

    saved = 0
    if save:
        for p in posts:
            is_selling, product_url = detect_is_selling(p["text"])
            virality = compute_virality(p["views"], p["likes"], p["replies"], p["reposts"])
            vid = db.save_viral_post(
                thread_id=p["thread_id"],
                code=p.get("code"),
                author_handle=p["author_handle"],
                text=p["text"],
                posted_at=datetime.utcnow().isoformat(),
                views=p["views"], likes=p["likes"], replies=p["replies"], reposts=p["reposts"],
                virality_score=virality,
                is_selling=1 if is_selling else 0,
                product_url=product_url,
                source="feed:for_you",
            )
            if vid:
                saved += 1
    return {"ok": True, "fetched": len(posts), "saved": saved, "posts": posts}


# ── HTML parsing (Threads embeds metrics in inline JSON) ──────────────────

def _extract_threads_metrics_from_html(html: str) -> dict:
    """
    Threads embeds post data in inline JSON blocks. Extract the most common fields.
    This is fragile; Meta changes the schema regularly.
    """
    if not html:
        return {}

    out = {
        "text": "",
        "views": 0,
        "likes": 0,
        "replies": 0,
        "reposts": 0,
        "author_handle": None,
        "thread_id": None,
        "posted_at": None,
    }

    # Extract og:description (often contains post text)
    m = re.search(r'<meta property="og:description" content="([^"]+)"', html)
    if m:
        out["text"] = re.sub(r"\\u[0-9a-fA-F]{4}", "", m.group(1))[:2000]

    # Extract counts from inline JSON patterns
    for key, patterns in {
        "likes": [r'"like_count":(\d+)'],
        "replies": [r'"text_post_app_info":\{"[^"]*"direct_reply_count":(\d+)',
                    r'"reply_count":(\d+)'],
        "reposts": [r'"repost_count":(\d+)', r'"text_post_app_info":\{[^}]*"repost_count":(\d+)'],
        "views": [r'"video_view_count":(\d+)', r'"view_count":(\d+)'],
    }.items():
        for pat in patterns:
            m = re.search(pat, html)
            if m:
                out[key] = int(m.group(1))
                break

    # Author handle
    m = re.search(r'"username":"([a-z0-9_.]+)"', html)
    if m:
        out["author_handle"] = m.group(1)

    # Thread id
    m = re.search(r'"pk":"(\d+)"', html)
    if m:
        out["thread_id"] = m.group(1)

    return out


# ── Public API ────────────────────────────────────────────────────────────

def scrape_single_post(url: str) -> dict | None:
    """
    Scrape a single Threads URL.
    Returns dict with metrics, or None on failure.
    """
    html = _brightdata_fetch(url)
    if not html:
        return None

    data = _extract_threads_metrics_from_html(html)
    if not data.get("text"):
        return None

    is_selling, product_url = detect_is_selling(data["text"])
    virality = compute_virality(
        views=data["views"], likes=data["likes"],
        replies=data["replies"], reposts=data["reposts"],
    )

    saved_id = db.save_viral_post(
        thread_id=data.get("thread_id"),
        author_handle=data.get("author_handle"),
        text=data["text"],
        posted_at=data.get("posted_at") or datetime.utcnow().isoformat(),
        views=data["views"],
        likes=data["likes"],
        replies=data["replies"],
        reposts=data["reposts"],
        virality_score=virality,
        is_selling=1 if is_selling else 0,
        product_url=product_url,
        source=f"manual:{url}",
    )

    return {
        "saved_id": saved_id,
        "virality_score": virality,
        "is_selling": is_selling,
        "is_viral": is_viral(data["views"], data["likes"], data["replies"], data["reposts"]),
        **data,
    }


def scrape_profile(handle: str, limit: int = 20) -> dict:
    """
    Scrape latest posts from a profile (e.g. competitor or own account).
    Threads profile URL pattern: https://www.threads.com/@<handle>
    """
    handle = handle.lstrip("@").strip()
    url = f"https://www.threads.com/@{handle}"
    html = _brightdata_fetch(url)

    if not html:
        return {"ok": False, "error": "fetch failed", "scraped": 0}

    # Extract thread permalinks from the profile HTML
    thread_codes = list(set(re.findall(r'/@[a-z0-9_.]+/post/([A-Za-z0-9_-]+)', html)))[:limit]

    scraped = 0
    for code in thread_codes:
        post_url = f"https://www.threads.com/@{handle}/post/{code}"
        result = scrape_single_post(post_url)
        if result:
            scraped += 1
        time.sleep(random.uniform(1.5, 3.5))

    return {"ok": True, "scraped": scraped, "found_codes": len(thread_codes)}


def _find_threads_urls_via_google(query: str, limit: int = 15) -> list[str]:
    """
    Use Web Unlocker on Google search with site:threads.com filter.
    More reliable than scraping Threads' own search (which is heavily JS-rendered).
    """
    google_url = (
        f"https://www.google.com/search?q="
        f"site%3Athreads.com+{query.replace(' ', '+')}&num={limit*2}"
    )
    html = _brightdata_fetch(google_url, force_js=True)
    if not html:
        return []

    # Pull Threads post URLs from Google results
    urls = re.findall(
        r'https?://(?:www\.)?threads\.(?:net|com)/@[a-z0-9_.]+/post/[A-Za-z0-9_-]+',
        html,
    )
    return list(dict.fromkeys(urls))[:limit]   # dedupe preserve order


def _find_threads_urls_via_threads_search(query: str, limit: int = 15) -> list[str]:
    """
    Direct Threads search. Needs JS rendering (force Web Unlocker).
    """
    search_url = f"https://www.threads.com/search?q={query.replace(' ', '%20')}"
    html = _brightdata_fetch(search_url, force_js=True)
    if not html:
        return []
    # Extract post shortcodes from embedded JSON
    codes = list(set(re.findall(r'"code":"([A-Za-z0-9_-]{10,12})"', html)))[:limit]
    return [f"https://www.threads.com/post/{code}" for code in codes]


def scrape_keyword(query: str, limit: int = 10) -> dict:
    """
    Find viral Threads posts for a keyword. Two-stage:
      1. Discovery via Google (Web Unlocker needed) → list of post URLs
      2. Scrape each URL individually for text + metrics
    Returns {ok, query, found, scraped, errors}
    """
    if not has_js_rendering():
        return {
            "ok": False,
            "error": "keyword search needs Web Unlocker (set BRIGHTDATA_UNLOCKER_API_KEY)",
            "scraped": 0,
        }

    urls = _find_threads_urls_via_google(query, limit=limit)
    if not urls:
        # Fallback: try Threads' own search
        urls = _find_threads_urls_via_threads_search(query, limit=limit)

    if not urls:
        return {"ok": False, "error": "no URLs found for query", "query": query, "scraped": 0}

    scraped = 0
    errors = []
    for u in urls[:limit]:
        try:
            result = scrape_single_post(u)
            if result and result.get("text"):
                scraped += 1
        except Exception as e:
            errors.append({"url": u, "error": str(e)})
        import time
        import random
        time.sleep(random.uniform(1.0, 2.0))

    return {
        "ok": True,
        "query": query,
        "found": len(urls),
        "scraped": scraped,
        "errors": errors,
        "source": f"keyword:{query}",
    }


def deep_research_feed(feed_limit: int = 100, similar_limit: int = 15) -> dict:
    """
    1. Scrape a large batch across active keywords.
    2. Identify the top viral posts.
    3. Search for similar posts and scrape them to build a deep dataset.
    """
    from . import analyzer
    keywords = db.get_seed_keywords(only_active=True)
    if not keywords:
        return {"ok": False, "scraped": 0, "similar_scraped": 0}

    total_scraped = 0
    per_kw = max(3, feed_limit // len(keywords))
    for kw_row in keywords:
        r = scrape_keyword(query=kw_row["keyword"], limit=per_kw)
        total_scraped += r.get("scraped", 0)

    recent_viral = db.get_viral_feed(limit=50)
    if not recent_viral:
        return {"ok": True, "scraped": total_scraped, "similar_scraped": 0}

    top_viral = sorted(recent_viral, key=lambda x: x.get("likes", 0) + x.get("replies", 0), reverse=True)[:3]
    
    similar_scraped = 0
    for v in top_viral:
        text = v.get("text", "")
        if len(text) > 10:
            query = text[:40].replace("\n", " ").strip()
            r = scrape_keyword(query=query, limit=similar_limit)
            similar_scraped += r.get("scraped", 0)
            
    analyzer.analyze_unanalyzed(limit=15)
    
    return {"ok": True, "scraped": total_scraped, "similar_scraped": similar_scraped}


def snapshot_my_account(handle: str = MY_HANDLE) -> dict:
    """
    Fetch your own profile page and build an account snapshot.
    Updates my_account_snapshots table.
    """
    handle = handle.lstrip("@").strip()
    url = f"https://www.threads.com/@{handle}"
    html = _brightdata_fetch(url)

    if not html:
        return {"ok": False, "error": "fetch failed"}

    # Extract follower count
    followers = 0
    m = re.search(r'"follower_count":(\d+)', html)
    if m:
        followers = int(m.group(1))

    # Extract post count
    post_count = 0
    m = re.search(r'"media_count":(\d+)', html)
    if m:
        post_count = int(m.group(1))

    db.save_account_snapshot(
        followers=followers,
        following=0,
        post_count=post_count,
        avg_views=0,
        avg_likes=0,
        avg_replies=0,
    )

    return {
        "ok": True,
        "handle": handle,
        "followers": followers,
        "post_count": post_count,
    }


# ── Manual entry helpers (no scraping needed) ─────────────────────────────

def _decode_unicode(s: str) -> str:
    """Decode \\uXXXX and HTML entities from scraped JSON-ish strings."""
    if not s:
        return s
    try:
        # JSON-style unicode escapes
        s = s.encode("utf-8").decode("unicode_escape", errors="replace")
    except Exception:
        pass
    try:
        import html as _html
        s = _html.unescape(s)
    except Exception:
        pass
    # surrogateescape cleanup
    try:
        s = s.encode("utf-16", "surrogatepass").decode("utf-16", errors="replace")
    except Exception:
        pass
    return s


def parse_posts_from_profile_html(html: str) -> list[dict]:
    """
    The profile HTML embeds each post inside a "thread_items" block which contains
    the caption text, metrics, and IDs. Extract them in one pass.
    """
    if not html:
        return []

    posts = []
    seen_pks = set()

    # Find every caption position and look in the surrounding window for metrics + pk.
    # Each post block is roughly 4-8KB of JSON in the source.
    cap_pattern = re.compile(r'"caption":\{"text":"((?:[^"\\]|\\.){10,3000}?)"')
    for cap_match in cap_pattern.finditer(html):
        text = cap_match.group(1)
        text = _decode_unicode(text)
        if not text or len(text) < 10:
            continue

        pos = cap_match.start()
        # The pk lives BEFORE the caption in the same post block. Scan back ~3000 chars.
        # The like_count lives AFTER the caption in the same block. Scan forward ~3000.
        before = html[max(0, pos - 4000): pos]
        after = html[pos: pos + 6000]
        window = before + after

        # pk → numeric Threads post id (closest before the caption)
        pks_in_window = re.findall(r'"pk":"(\d{17,20})"', window)
        thread_id = pks_in_window[-1] if pks_in_window else None
        # Skip duplicates
        if thread_id and thread_id in seen_pks:
            continue
        if thread_id:
            seen_pks.add(thread_id)

        # Shortcode (URL-friendly id)
        code_match = re.search(r'"code":"([A-Za-z0-9_-]{8,15})"', after[:2000])
        code = code_match.group(1) if code_match else None

        # Metrics (look in the AFTER window which is where this post's metrics block lives)
        def _first(name):
            m = re.search(rf'"{name}":(\d+)', after[:4000])
            return int(m.group(1)) if m else 0

        likes = _first("like_count")
        replies = _first("direct_reply_count") or _first("reply_count")
        reposts = _first("repost_count")
        quotes = _first("quote_count")
        # Views only exist for video posts (Threads doesn't expose view counts on text)
        views = _first("video_play_count") or _first("view_count")

        posts.append({
            "thread_id": thread_id,
            "code": code,
            "text": text,
            "views": views,
            "likes": likes,
            "replies": replies,
            "reposts": reposts + quotes,  # treat quote-tweets as reposts
        })

    return posts


def extract_post_shortcodes(html: str) -> list[str]:
    """Legacy helper kept for backwards compatibility."""
    if not html:
        return []
    codes = list(set(re.findall(r'"code":"([A-Za-z0-9_-]{8,15})"', html)))
    return [c for c in codes if "_" not in c and not c.endswith("US") and not c.endswith("RU")]


def sync_my_profile(handle: str = MY_HANDLE, limit: int = 50) -> dict:
    """
    Pull the entire visible feed for a profile (your own account) in ONE fetch.
    Profile HTML has captions + metrics embedded — no need to re-fetch each post.
    Returns {ok, imported, found, errors, posts}
    """
    profile_url = f"https://www.threads.com/@{handle.lstrip('@')}"
    html = _brightdata_fetch(profile_url)
    if not html:
        return {"ok": False, "error": "could not fetch profile", "imported": 0}

    # Snapshot account meta in the same fetch
    try:
        followers = 0
        m = re.search(r'"follower_count":(\d+)', html)
        if m:
            followers = int(m.group(1))
        post_count_m = re.search(r'"media_count":(\d+)', html)
        post_count = int(post_count_m.group(1)) if post_count_m else 0
        if followers or post_count:
            db.save_account_snapshot(
                followers=followers, following=0, post_count=post_count,
                avg_views=0, avg_likes=0, avg_replies=0,
            )
    except Exception:
        pass

    auth = "authenticated" if is_authenticated() else "NO SESSION (login wall expected)"
    log.info("sync_my_profile @%s: fetched %d bytes [%s]", handle, len(html or ""), auth)
    if _looks_like_login_wall(html):
        log.warning("sync_my_profile @%s: got the LOGIN WALL, not profile data. "
                    "Set THREADS_SESSIONID/THREADS_COOKIE in .env.", handle)
    parsed = parse_posts_from_profile_html(html)[:limit]
    log.info("sync_my_profile @%s: parsed %d posts from HTML", handle, len(parsed))
    result = {"ok": True, "found": len(parsed), "imported": 0, "updated": 0, "errors": []}

    for post in parsed:
        try:
            # If we already have this thread_id in my_posts, just update its stats.
            existing_id = None
            try:
                with db.conn() as c:
                    cur = c.cursor()
                    cur.execute(
                        db._q("SELECT id FROM my_posts WHERE thread_id_external = ? LIMIT 1"),
                        (post["thread_id"],),
                    )
                    row = cur.fetchone()
                    if row:
                        existing_id = (row["id"] if hasattr(row, "keys") else row[0])
            except Exception:
                pass

            if existing_id:
                db.update_my_post_stats(
                    post_id=existing_id,
                    views=post["views"], likes=post["likes"],
                    replies=post["replies"], reposts=post["reposts"],
                    posted=True,
                )
                result["updated"] += 1
                continue

            new_id = db.save_my_post(
                content=post["text"],
                format=None,
                hook=post["text"].split("\n")[0][:120],
            )
            db.update_my_post_stats(
                post_id=new_id,
                views=post["views"], likes=post["likes"],
                replies=post["replies"], reposts=post["reposts"],
                posted=True,
            )
            # Attach external thread id for future re-syncs
            try:
                with db.conn() as c:
                    c.cursor().execute(
                        db._q("UPDATE my_posts SET thread_id_external=? WHERE id=?"),
                        (post["thread_id"], new_id),
                    )
            except Exception:
                pass

            result["imported"] += 1

        except Exception as e:
            result["errors"].append({"text_preview": post["text"][:80], "error": str(e)})

    log.info("sync_my_profile @%s done: imported=%d updated=%d errors=%d",
             handle, result["imported"], result["updated"], len(result["errors"]))
    return result


def import_my_post_from_url(url: str, my_handle: str = MY_HANDLE) -> dict | None:
    """
    Scrape a single Threads post URL and save it as one of MY posts (my_posts table).
    Use this to backfill the RL loop with posts you've already published.
    """
    html = _brightdata_fetch(url)
    if not html:
        return {"ok": False, "error": "fetch failed"}

    data = _extract_threads_metrics_from_html(html)
    if not data.get("text"):
        return {"ok": False, "error": "no post text found"}

    # If author doesn't match, refuse (likely user pasted someone else's post here)
    author = (data.get("author_handle") or "").lower().strip()
    if my_handle and author and author != my_handle.lower().strip():
        return {
            "ok": False,
            "error": f"author mismatch: post belongs to @{author}, not @{my_handle}",
        }

    # Save into my_posts as a posted entry
    post_id = db.save_my_post(
        content=data["text"],
        format=None,  # unknown, model can infer later
        hook=data["text"].split("\n")[0][:120] if data.get("text") else "",
    )
    score = db.update_my_post_stats(
        post_id=post_id,
        views=data["views"],
        likes=data["likes"],
        replies=data["replies"],
        reposts=data["reposts"],
        posted=True,
    )

    # Also store the external thread_id for re-fetching later
    from .db import conn as _conn
    if data.get("thread_id"):
        with _conn() as c:
            c.execute(
                "UPDATE my_posts SET thread_id_external=? WHERE id=?",
                (data["thread_id"], post_id),
            )

    return {
        "ok": True,
        "post_id": post_id,
        "score": score,
        "text_preview": data["text"][:120],
        "views": data["views"],
        "likes": data["likes"],
        "replies": data["replies"],
        "reposts": data["reposts"],
    }


def import_my_posts_bulk(urls: list[str], my_handle: str = MY_HANDLE) -> dict:
    """Import multiple post URLs in sequence."""
    import time
    results = {"imported": 0, "failed": 0, "errors": [], "details": []}
    for u in urls:
        u = u.strip()
        if not u or not u.startswith("http"):
            continue
        r = import_my_post_from_url(u, my_handle=my_handle)
        if r and r.get("ok"):
            results["imported"] += 1
            results["details"].append(r)
        else:
            results["failed"] += 1
            results["errors"].append({"url": u, "error": (r or {}).get("error", "unknown")})
        time.sleep(random.uniform(1.5, 3.0))
    return results


def add_viral_manually(text: str, author: str = None,
                       views: int = 0, likes: int = 0,
                       replies: int = 0, reposts: int = 0,
                       source_url: str = None) -> int:
    """User pastes a viral post they saw. Bypass scraping."""
    is_selling, product_url = detect_is_selling(text)
    virality = compute_virality(views, likes, replies, reposts)
    return db.save_viral_post(
        author_handle=author,
        text=text,
        posted_at=datetime.utcnow().isoformat(),
        views=views,
        likes=likes,
        replies=replies,
        reposts=reposts,
        virality_score=virality,
        is_selling=1 if is_selling else 0,
        product_url=product_url,
        source=source_url or "manual",
    )
