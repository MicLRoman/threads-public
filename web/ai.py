"""
Thin AI client wrapper.

Backend priority:
  1. Gemini   (GEMINI_API_KEY)  ← default now
  2. Anthropic(ANTHROPIC_API_KEY)
  3. Groq     (GROQ_API_KEY)

Gemini is called with an automatic MODEL FALLBACK CHAIN: the free-tier key
returns 429 (quota) / 503 (overloaded) / 404 (model retired) unpredictably
per-model, so instead of retrying the same model we roll over to the next one.
That is what makes generation "just work" instead of dying on a single 429.
"""
import os
import time
import httpx
from dotenv import load_dotenv

from .logger import get_logger

log = get_logger("ai")

load_dotenv()

# Load .env from the parent threads-ai/ directory too
parent_env = os.path.join(os.path.dirname(__file__), "..", ".env")
if os.path.exists(parent_env):
    load_dotenv(parent_env, override=False)


def _clean_env(name: str) -> str:
    """Strip whitespace and accidental surrounding quotes from a .env value."""
    return os.getenv(name, "").strip().strip('"').strip("'")


GEMINI_API_KEY = _clean_env("GEMINI_API_KEY")
ANTHROPIC_API_KEY = _clean_env("ANTHROPIC_API_KEY")
GROQ_API_KEY = _clean_env("GROQ_API_KEY")

GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-4-5")

# Primary Gemini model (override with GEMINI_MODEL in .env).
# flash-lite is the default: fast (~2s) and returns COMPLETE JSON. The "thinking"
# preview models (gemini-3-flash-preview) burn the output-token budget on hidden
# reasoning and truncate JSON at low max_tokens, so they sit in the fallback tail.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-flash-lite-latest")

# Verified-working fallbacks (probed live against this account's key).
# Order = fast/reliable/complete-JSON first, then quality, then last-resort.
_GEMINI_FALLBACK_CHAIN = [
    "gemini-flash-lite-latest",
    "gemini-2.0-flash",
    "gemini-3-flash-preview",
    "gemini-flash-latest",
]

_GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/models"


def chat(system: str, user: str, max_tokens: int = 700, temperature: float = 0.9,
         json_mode: bool = False) -> str:
    """Universal chat. Returns text (or a JSON string if json_mode=True)."""
    if GEMINI_API_KEY:
        return _gemini(system, user, max_tokens, temperature, json_mode)
    if ANTHROPIC_API_KEY:
        return _anthropic(system, user, max_tokens, temperature, json_mode)
    if GROQ_API_KEY:
        return _groq(system, user, max_tokens, temperature, json_mode)
    raise RuntimeError(
        "No AI key configured. Add GEMINI_API_KEY (free at aistudio.google.com), "
        "GROQ_API_KEY, or ANTHROPIC_API_KEY to web/.env"
    )


# ── Gemini ─────────────────────────────────────────────────────────────────

def _gemini_models() -> list[str]:
    """Primary model first, then the rest of the fallback chain (deduped)."""
    seen, out = set(), []
    for m in [GEMINI_MODEL] + _GEMINI_FALLBACK_CHAIN:
        if m and m not in seen:
            seen.add(m)
            out.append(m)
    return out


def _gemini_extract(data: dict) -> str | None:
    """Pull text out of a Gemini response, tolerating partial/blocked replies."""
    cands = data.get("candidates") or []
    if not cands:
        return None
    parts = (cands[0].get("content") or {}).get("parts") or []
    text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    return text or None


def _gemini(system: str, user: str, max_tokens: int, temperature: float,
            json_mode: bool) -> str:
    gen_config = {"temperature": temperature, "maxOutputTokens": max_tokens}
    if json_mode:
        gen_config["responseMimeType"] = "application/json"

    body = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": gen_config,
    }
    headers = {"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}

    mode = "json" if json_mode else "text"
    log.info("gemini call (%s, max_tokens=%d) chain=%s", mode, max_tokens, _gemini_models())

    last_err = "unknown"
    for model in _gemini_models():
        url = f"{_GEMINI_BASE}/{model}:generateContent"
        for attempt in range(2):  # one retry per model for transient network blips
            t0 = time.time()
            try:
                resp = httpx.post(url, headers=headers, json=body, timeout=90)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_err = f"{model}: {type(e).__name__}"
                log.warning("gemini %s network err %s (attempt %d), retrying", model, type(e).__name__, attempt + 1)
                time.sleep(1.0)
                continue  # retry same model once

            dt = time.time() - t0
            if resp.status_code == 200:
                text = _gemini_extract(resp.json())
                if text:
                    log.info("gemini %s -> 200 in %.1fs (%d chars)", model, dt, len(text))
                    return text
                last_err = f"{model}: empty response (finishReason blocked?)"
                log.warning("gemini %s -> 200 but EMPTY in %.1fs, rolling over", model, dt)
                break  # roll over to next model

            # Quota / overload / retired / bad-request → switch to the next model.
            if resp.status_code in (429, 503, 404, 400):
                snippet = resp.text[:140].replace("\n", " ")
                last_err = f"{model}: HTTP {resp.status_code} {snippet}"
                log.warning("gemini %s -> %d in %.1fs, rolling to next model", model, resp.status_code, dt)
                break

            last_err = f"{model}: HTTP {resp.status_code} {resp.text[:120]}"
            log.error("gemini %s -> unexpected %d: %s", model, resp.status_code, resp.text[:120])
            break

    log.error("gemini FAILED on all models. last=%s", last_err)
    raise RuntimeError(f"Gemini failed on all models. Last error → {last_err}")


# ── Groq ───────────────────────────────────────────────────────────────────

def _groq(system: str, user: str, max_tokens: int, temperature: float, json_mode: bool) -> str:
    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    for attempt in range(4):
        resp = httpx.post(
            "https://api.groq.com/openai/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {GROQ_API_KEY}",
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=60,
        )
        if resp.status_code == 429 and attempt < 3:
            try:
                retry_after = float(resp.headers.get("retry-after", 15))
            except ValueError:
                retry_after = 15.0
            print(f"[ai] groq 429. Sleeping {retry_after}s...", flush=True)
            if retry_after > 60:
                resp.raise_for_status()
            time.sleep(retry_after)
            continue

        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"].strip()


# ── Anthropic ──────────────────────────────────────────────────────────────

def _anthropic(system: str, user: str, max_tokens: int, temperature: float, json_mode: bool) -> str:
    import anthropic
    client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

    if json_mode:
        system += "\n\nIMPORTANT: Return ONLY valid JSON, with no markdown formatting or other text."

    resp = client.messages.create(
        model=ANTHROPIC_MODEL,
        max_tokens=max_tokens,
        temperature=temperature,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    return resp.content[0].text.strip()


def is_configured() -> tuple[bool, str]:
    if GEMINI_API_KEY:
        return True, f"gemini:{GEMINI_MODEL}"
    if ANTHROPIC_API_KEY:
        return True, f"anthropic:{ANTHROPIC_MODEL}"
    if GROQ_API_KEY:
        return True, f"groq:{GROQ_MODEL}"
    return False, "none"
