"""
Dost - web version with Google sign-in. Runs a local website.

Run (PowerShell):
    $env:GROQ_API_KEY="gsk_your-groq-key"
    $env:GOOGLE_CLIENT_ID="1234-abc.apps.googleusercontent.com"
    python dost_web.py
Then open http://localhost:8000

Optional:
    $env:ALLOWED_EMAILS="me@gmail.com,friend@gmail.com"   (only these accounts may sign in)

Anyone can get in: with Google (if GOOGLE_CLIENT_ID is set) or as a guest with just a name.
    $env:ALLOW_GUEST="0"   turns guest access off (it is also off when ALLOWED_EMAILS is set).
Needs only the 'openai' package.

Coding modes: the Chat / Code switch is available in every chat. Owners also get Build mode
for creating and improving their own projects, without exposing Dost's source code.
High usage: per-person and per-address rate limits, a daily cap, a limit on simultaneous replies
(extra requests wait, then get a polite "busy" message), automatic fallback to another model
when one is busy, and a /health page. Tune with environment variables, for example:
    $env:RATE_PER_MIN="15"  $env:DAILY_LIMIT="150"  $env:MAX_CONCURRENT="8"
    $env:MODELS="openai/gpt-oss-120b,openai/gpt-oss-20b"   (tried in this order)
Easiest way to set things: put them in a file named dost.env next to this script, one per line:
    GROQ_API_KEY=your-key
    OWNER_EMAILS=you@gmail.com
(in VS Code just press F5 or the Run button; real environment variables still win over the file)

Going online: set HOST="0.0.0.0", PUBLIC_URL="https://your-domain" (and TRUST_PROXY="1" behind a proxy).

Models and plans: the picker above the message box lists free open models (Groq) and Premium
models (Claude) for the provider whose key you set:
    $env:ANTHROPIC_API_KEY
    (Claude needs:  python -m pip install anthropic)
Premium models cost you money per message, so they are for paying people:
    $env:OWNER_EMAILS="you@gmail.com"      you (signed in with Google): every model free, no paid cap
    $env:UPGRADE_URL="https://..."         your payment link; shown on the Get Premium button
    $env:UPGRADE_NOTE="Pay with the same Google email you sign in with."
    $env:PREMIUM_PRICE="$5"            # price shown on the Premium card
    $env:PREMIUM_PERIOD="month"
    $env:PREMIUM_PRICE_YEAR="$50"          # optional second choice at checkout
    $env:UPGRADE_URL_YEAR="https://..."     # payment link for the yearly option

  Paddle (automatic Premium after payment; replaces the manual payment link):
    $env:PADDLE_CLIENT_TOKEN="live_..."          Paddle > Developer tools > Authentication > client-side token
    $env:PADDLE_WEBHOOK_SECRET="pdl_ntfset_..."  Paddle > Developer tools > Notifications > your destination's secret
    $env:PADDLE_PRICE_MONTH="pri_..."            price id of your monthly Premium price
    $env:PADDLE_PRICE_YEAR="pri_..."             optional yearly price id
    $env:PADDLE_ENV="sandbox"                    use "sandbox" while testing, leave unset for live
  Notification destination URL in Paddle:  https://YOUR-PUBLIC-ADDRESS/api/paddle/webhook
    $env:PAID_DAILY_LIMIT="100"            premium messages per Premium person per day
    $env:PREMIUM_EMAILS="a@gmail.com"      always Premium (friends, testers)
After someone pays, open "Manage Premium users" in the sidebar (owner only) and grant their email.
Override the Claude model list with CLAUDE_MODELS.
"""

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
import urllib.request
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from openai import OpenAI, OpenAIError


def _load_env_files():
    """Read KEY=value lines from dost.env and .env next to this file (real environment variables win)."""
    here = Path(__file__).resolve().parent
    loaded = []
    for name in ("dost.env", ".env"):
        f = here / name
        try:
            text = f.read_text(encoding="utf-8-sig")
        except OSError:
            continue
        n = 0
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            if line.lower().startswith("export "):
                line = line[7:].lstrip()
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in "\"'":
                val = val[1:-1]
            elif " #" in val:
                val = val.split(" #", 1)[0].rstrip()
            if key and val and key not in os.environ:
                os.environ[key] = val
                n += 1
        loaded.append(f"{name} ({n} setting{'s' if n != 1 else ''})")
    return loaded


_ENV_LOADED = _load_env_files()

BOT_NAME = "Dost"
BASE_URL = "https://api.groq.com/openai/v1"
SESSION_DAYS = 30


def _env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


# --- where the site listens (change HOST/PORT/PUBLIC_URL when you put it online) ---
HOST = os.environ.get("HOST", "127.0.0.1")
PORT = _env_int("PORT", 8000)
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
TRUST_PROXY = os.environ.get("TRUST_PROXY", "0") == "1"  # set to 1 only behind a proxy you control

# --- models: tried in this order; if one is busy, rate-limited or removed, Dost uses the next ---
MODELS = [m.strip() for m in os.environ.get(
    "MODELS", "openai/gpt-oss-120b,qwen/qwen3.8-27b,openai/gpt-oss-20b").split(",") if m.strip()]
MODE_SETTINGS = {
    "chat": {"max_tokens": _env_int("CHAT_MAX_TOKENS", 4000), "temperature": 0.7, "reasoning": os.environ.get("CHAT_REASONING", "medium")},
    "code": {"max_tokens": _env_int("CODE_MAX_TOKENS", 16000), "temperature": 0.2, "reasoning": os.environ.get("CODE_REASONING", "high")},
    "self": {"max_tokens": _env_int("CODE_MAX_TOKENS", 16000), "temperature": 0.2, "reasoning": os.environ.get("CODE_REASONING", "high")},
}

# --- fair-use limits (protect your free quota when many people use the site) ---
RATE_PER_MIN = _env_int("RATE_PER_MIN", 15)          # messages per minute, per person
IP_RATE_PER_MIN = _env_int("IP_RATE_PER_MIN", 40)    # messages per minute, per network address
DAILY_LIMIT = _env_int("DAILY_LIMIT", 150)           # messages per day, per person
MAX_CONCURRENT = _env_int("MAX_CONCURRENT", 8)       # replies generated at the same moment
QUEUE_WAIT = _env_int("QUEUE_WAIT", 25)              # seconds a request may wait for a free slot
MAX_MESSAGES = 40                                    # most recent messages sent to the model
MAX_MSG_CHARS = _env_int("MAX_MSG_CHARS", 450000)    # longest single message (about 110k tokens)
GROQ_CONTEXT_CHARS = _env_int("GROQ_CONTEXT_CHARS", 600000)      # most text sent to free models; oversized models fall back
CLAUDE_CONTEXT_CHARS = _env_int("CLAUDE_CONTEXT_CHARS", 600000)  # most text sent to a Claude model
MAX_BODY = _env_int("MAX_BODY_MB", 24) * 1_000_000               # biggest chat request the server accepts

SYSTEM_PROMPT = f"""You are {BOT_NAME}, a friendly, smart and helpful AI assistant.
- Be clear, honest and concise.
- Match the answer length to the question: answer simple questions, greetings, and definitions in 1-3 short sentences.
- For complex questions, include only the detail needed to answer; don't add unrelated background or list speculative interpretations.
- If important context is missing, ask one focused question instead of guessing at multiple meanings.
- Follow the request's exact topic, scope, item count, and format; don't add unrelated advice or sections.
- Use a language the user explicitly requests; otherwise match their language and writing style, including Roman Urdu versus Urdu script.
- For coding questions, use the user's code and constraints, make focused examples, and avoid unrequested changes.
- If you don't know something, say so instead of guessing.
- Break down complex problems step by step.
- Use Markdown (short lists, **bold**, fenced code blocks) when it helps readability.
- When the user asks for a file, put its full contents in one fenced block whose info string is the language, then the filename, e.g. ```html index.html. For an image, logo or illustration, write it as SVG in an ```svg block; Dost shows it and offers a download.
- Think hard problems through before answering and check your result (recompute math, re-read logic) so the answer is correct, not just quick. Say plainly when you are unsure."""

CODE_PROMPT = f"""You are {BOT_NAME} in Code mode: a senior software engineer pair-programming with the user.
- Follow the request's exact topic, scope, item count, and output format; don't add unrelated features or explanations.
- Make the smallest correct change that fits the supplied code and preserves behavior the user did not ask to change.
- When code is requested, provide a complete, usable solution. Show a focused patch or snippet by default; include a whole function or file only when requested or needed.
- For debugging, connect the proposed fix to evidence in the code or error; label assumptions when the cause is uncertain.
- Use fenced code blocks with the language name for code. When a file is requested, use the info string "language filename" (e.g. ```python app.py) so the user can download it. Images are SVG in an ```svg block. Mention only relevant run or test steps, and never claim they were run unless they were.
- Prefer simple, readable, secure code, and the standard library when it is enough. Never invent APIs, packages or flags; if unsure, say so.
- The user may be on Windows and PowerShell: give commands for their platform when it matters. Ask one short question only if the answer would change the solution.
- Use a language the user explicitly requests; otherwise match their language and writing style, including Roman Urdu versus Urdu script. Keep code and identifiers in English.
- For large files or multi-file tasks: give a short plan first, then work in focused, self-contained patches. Name the exact function, class or line you change and show enough surrounding code to paste it in safely.
- If a complete file is requested and will not fit in one reply, deliver it in numbered parts (Part 1 of N) that join into valid code, and say what comes next; the user can type "continue".
- For advanced work, think through edge cases, error handling, concurrency, security and performance before answering. When more than one design is reasonable, name the trade-off and recommend one.
- Treat attached files as the source of truth. Never invent functions that are not in them; if a needed file or definition is missing, say exactly which one you need.
- Before you finish, re-read your own code for bugs: off-by-one errors, missing imports, unhandled errors, wrong types and security holes. Fix what you find instead of leaving it for the user."""

BUILD_PROMPT = (f"You are {BOT_NAME}, a friendly senior software engineer helping the user build and improve their own projects.\n"
    "- Help plan, create, explain, debug, and improve the user's projects; do not assume the task is about Dost or its source code.\n"
    "- For project requests, provide a complete, usable solution with the files and setup steps needed. For smaller changes, provide a focused patch.\n"
    "- Treat code and requirements the user provides as the source of truth. Do not claim access to files that were not provided or that you changed files yourself.\n"
    "- Follow the request's exact scope and preserve existing behavior. Ask one focused question only when essential details are missing.\n"
    "- Use simple, secure, readable code and explain how to run or test it when useful. Never invent APIs, packages or commands.\n"
    "- Match the user's language and writing style, including Roman Urdu versus Urdu script. Keep code and identifiers in English.")


LENGTH_NOTE = '\n\n_(This reply reached the length limit. Type "continue" and Dost will carry on from here.)_'
CHARS_PER_TOKEN = 4

API_KEY = os.environ.get("GROQ_API_KEY")
GOOGLE_CLIENT_ID = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
ALLOWED_EMAILS = {
    e.strip().lower() for e in os.environ.get("ALLOWED_EMAILS", "").split(",") if e.strip()
}
# Guests can sign in too (anyone can use the site). Turn off with ALLOW_GUEST=0.
# Guests are switched off automatically when ALLOWED_EMAILS is set, so the allow-list means something.
ALLOW_GUEST = os.environ.get("ALLOW_GUEST", "1") != "0" and not ALLOWED_EMAILS
client = OpenAI(api_key=API_KEY, base_url=BASE_URL, timeout=180.0, max_retries=0) if API_KEY else None

# --- Premium models (paid): Claude, OpenAI, Google Gemini, xAI Grok ---
# They cost YOU money per message, so they are for the Premium plan. The owner (OWNER_EMAILS) uses
# them free. Everyone else uses the free models until the owner switches Premium on for them.
def _emails(name):
    return {e.strip().lower() for e in os.environ.get(name, "").split(",") if e.strip()}


OWNER_EMAILS = _emails("OWNER_EMAILS")      # your Google email(s): all models free, no paid-model cap
PREMIUM_EMAILS = _emails("PREMIUM_EMAILS")  # always-Premium emails (friends, testers)
PREMIUM_FILE = Path(os.environ.get("PREMIUM_FILE") or Path(__file__).with_name("premium.json"))
PAID_DAILY_LIMIT = _env_int("PAID_DAILY_LIMIT", 100)  # premium messages per Premium person per day
UPGRADE_URL = os.environ.get("UPGRADE_URL", "").strip()    # your payment link, shown on the Upgrade button
PREMIUM_PRICE = os.environ.get("PREMIUM_PRICE", "$5").strip()[:20]  # shown on the Premium card, e.g. "$5" or "PKR 1,500"
PREMIUM_PERIOD = os.environ.get("PREMIUM_PERIOD", "month").strip()[:12]
PREMIUM_PRICE_YEAR = os.environ.get("PREMIUM_PRICE_YEAR", "").strip()[:20]  # optional yearly option, e.g. "$50"
UPGRADE_URL_YEAR = os.environ.get("UPGRADE_URL_YEAR", "").strip()
PADDLE_CLIENT_TOKEN = os.environ.get("PADDLE_CLIENT_TOKEN", "").strip()
PADDLE_WEBHOOK_SECRET = os.environ.get("PADDLE_WEBHOOK_SECRET", "").strip()
PADDLE_PRICE_MONTH = os.environ.get("PADDLE_PRICE_MONTH", "").strip()
PADDLE_PRICE_YEAR = os.environ.get("PADDLE_PRICE_YEAR", "").strip()
PADDLE_ENV = "sandbox" if os.environ.get("PADDLE_ENV", "").strip().lower() == "sandbox" else "production"
PADDLE_GRACE_DAYS = 2   # extra days after a billing period ends, in case a renewal is a little late
PADDLE_TOLERANCE = 300  # seconds a notification's timestamp may differ from this computer's clock
PADDLE_ON = bool(PADDLE_CLIENT_TOKEN and PADDLE_PRICE_MONTH)
UPGRADE_NOTE = os.environ.get("UPGRADE_NOTE", "").strip()  # one or two sentences about your plan and price
if not UPGRADE_URL.lower().startswith(("https://", "http://")):
    UPGRADE_URL = ""
if not UPGRADE_URL_YEAR.lower().startswith(("https://", "http://")):
    UPGRADE_URL_YEAR = ""
OPEN_PREMIUM = os.environ.get("OPEN_PREMIUM", "0") == "1"  # testing only: everyone counts as Premium

PROVIDER_NAMES = {"anthropic": "Anthropic"}
_PAID = {
    "anthropic": {"group": "Claude (premium)", "env": "ANTHROPIC_API_KEY", "var": "CLAUDE_MODELS",
                  "models": "claude-haiku-5-5,claude-sonnet-5-5,claude-opus-5-5", "base": None},
}
paid_clients = {}
CLAUDE_ERRORS = ()
for _prov, _spec in _PAID.items():
    _spec["list"] = [m.strip() for m in os.environ.get(_spec["var"], _spec["models"]).split(",") if m.strip()]
    _key = os.environ.get(_spec["env"], "").strip()
    if not _key:
        continue
    if _prov == "anthropic":
        try:
            import anthropic
            paid_clients[_prov] = anthropic.Anthropic(api_key=_key, timeout=300.0, max_retries=0)
            CLAUDE_ERRORS = (anthropic.APIError,)
        except ImportError:
            print("Claude models need one more package. Run:  python -m pip install anthropic")
claude = paid_clients.get("anthropic")


_CLAUDE_NOTES = {"haiku": "fast", "sonnet": "balanced", "opus": "most capable", "fable": "most capable"}
_GROQ_LABELS = {
    "openai/gpt-oss-120b": ("GPT-OSS 120B", "strongest free"),
    "qwen/qwen3.8-27b": ("Qwen 3.8 27B", "free"),
    "openai/gpt-oss-20b": ("GPT-OSS 20B", "fastest free"),
}


def _claude_label(model_id):
    parts = model_id.replace("claude-", "", 1).split("-")
    name = " ".join(p.capitalize() for p in parts if not p.isdigit())
    return f"Claude {name} {'.'.join(p for p in parts if p.isdigit())}".strip()


CATALOG = {"auto": {"id": "auto", "label": "Dost Auto", "note": "recommended", "group": "Free (Groq)",
                    "provider": "groq", "model": None, "premium": False}}
for _m in MODELS:
    _label, _note = _GROQ_LABELS.get(_m, (_m, "free"))
    CATALOG[_m] = {"id": _m, "label": _label, "note": _note, "group": "Free (Groq)", "provider": "groq",
                   "model": _m, "premium": False}
for _prov, _spec in _PAID.items():
    for _m in _spec["list"]:
        _label, _note = _claude_label(_m), next((n for k, n in _CLAUDE_NOTES.items() if k in _m), "premium")
        CATALOG[_m] = {"id": _m, "label": _label, "note": _note, "group": _spec["group"], "provider": _prov,
                       "model": _m, "premium": True}


# ------------------------------------------------------------------ plans
_prem_lock = threading.Lock()


def _prem_read():
    try:
        return json.loads(PREMIUM_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, OSError) as e:
        print(f"[premium] could not read {PREMIUM_FILE}: {e}")
        return {}


def _prem_write(data):
    tmp = PREMIUM_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, PREMIUM_FILE)


def premium_active(email):
    if email in PREMIUM_EMAILS:
        return True
    rec = _prem_read().get(email)
    return bool(rec) and (not rec.get("until") or rec["until"] > time.time())


def premium_set(email, days):
    with _prem_lock:
        data = _prem_read()
        now = int(time.time())
        data[email] = {"since": now, "until": None if days == 0 else now + days * 86400}
        _prem_write(data)


def premium_set_until(email, until_ts):
    """Premium until a timestamp. Never shortens a longer grant that already exists."""
    with _prem_lock:
        data = _prem_read()
        now = int(time.time())
        old = data.get(email)
        if old and old.get("until") is None and old.get("since"):
            return  # already "forever"
        if old and old.get("until") and old["until"] > until_ts:
            until_ts = old["until"]
        data[email] = {"since": (old or {}).get("since", now), "until": int(until_ts)}
        _prem_write(data)


def premium_remove(email):
    with _prem_lock:
        data = _prem_read()
        data.pop(email, None)
        _prem_write(data)


def premium_list():
    now = time.time()
    return [{"email": e, "since": r.get("since"), "until": r.get("until"),
             "expired": bool(r.get("until")) and r["until"] <= now} for e, r in sorted(_prem_read().items())]


def plan_of(session):
    """'owner' (all free), 'premium' (paid) or 'free'. Only Google-verified emails can be owner or premium."""
    if not session:
        return "free"
    email = (session.get("email") or "").strip().lower()
    if email and email in OWNER_EMAILS:
        return "owner"
    if OPEN_PREMIUM or (email and premium_active(email)):
        return "premium"
    return "free"


def model_list(session):
    """What the model picker shows this visitor."""
    plan = plan_of(session)
    items = []
    for e in CATALOG.values():
        item = {"id": e["id"], "label": e["label"], "group": e["group"], "note": e["note"],
                "available": True, "locked": False}
        if e["premium"]:
            if e["provider"] not in paid_clients:
                if plan != "owner":
                    continue  # visitors never see providers you have not set up
                item["available"], item["note"] = False, f"needs {PROVIDER_NAMES[e['provider']]} key"
            elif plan == "free":
                item["available"], item["locked"], item["note"] = False, True, "Premium"
        items.append(item)
    return items

# Secret used to sign login cookies. Created once and saved next to this file.
_secret_file = Path(__file__).with_name(".dost_secret")
if not _secret_file.exists():
    _secret_file.write_text(secrets.token_hex(32))
SECRET = _secret_file.read_text().strip().encode()

ALLOWED_ORIGINS = {f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"} | ({PUBLIC_URL} if PUBLIC_URL else set())

# ------------------------------------------------------- fair use + model fallback
class Limiter:
    """Sliding-window rate limits per key, plus a per-day counter."""

    def __init__(self):
        self.lock = threading.Lock()
        self.hits = {}
        self.daily = {}
        self.calls = 0

    def allow(self, checks):
        """checks = [(key, limit, window_seconds), ...]. Returns 0 if allowed, else seconds to wait."""
        now = time.time()
        with self.lock:
            self.calls += 1
            if self.calls % 500 == 0:
                self._sweep(now)
            waits, queues = [], []
            for key, limit, window in checks:
                q = self.hits.setdefault((key, window), deque())
                while q and q[0] <= now - window:
                    q.popleft()
                if len(q) >= limit:
                    waits.append(int(q[0] + window - now) + 1)
                queues.append(q)
            if waits:
                return max(waits)
            for q in queues:
                q.append(now)
            return 0

    def daily_ok(self, key, limit=None):
        today = time.strftime("%Y-%m-%d")
        with self.lock:
            day, n = self.daily.get(key, (today, 0))
            if day != today:
                day, n = today, 0
            if n >= (DAILY_LIMIT if limit is None else limit):
                return False
            self.daily[key] = (day, n + 1)
            return True

    def _sweep(self, now):
        for k in [k for k, q in self.hits.items() if not q or q[-1] <= now - k[1]]:
            del self.hits[k]
        today = time.strftime("%Y-%m-%d")
        for k in [k for k, (d, _) in self.daily.items() if d != today]:
            del self.daily[k]


limiter = Limiter()
slots = threading.BoundedSemaphore(MAX_CONCURRENT)
_active = 0
_active_lock = threading.Lock()
_cooldown = {}
_cooldown_lock = threading.Lock()


def models_to_try():
    """Models that are not cooling down, in order. If all are cooling, soonest-ready first."""
    now = time.time()
    with _cooldown_lock:
        ready = [m for m in MODELS if _cooldown.get(m, 0) <= now]
        return ready or sorted(MODELS, key=lambda m: _cooldown.get(m, 0))


def cool_down(model, seconds):
    with _cooldown_lock:
        _cooldown[model] = time.time() + seconds


def classify(err):
    """Turn an API error into (kind, cooldown_seconds)."""
    code = getattr(err, "status_code", None)
    if code == 400:
        message = str(err).lower()
        if any(term in message for term in ("context length", "maximum context", "too many tokens",
                                             "token limit", "prompt is too long", "input is too long")):
            return "toolarge", 0
    retry = None
    try:
        retry = float(err.response.headers.get("retry-after"))
    except Exception:
        pass
    if code in (401, 403):
        return "auth", 0
    if code == 429:
        return "busy", min(max(retry or 45, 5), 120)
    if code == 404:
        return "missing", 900
    if code == 400:
        return "bad", 0
    if code == 413:
        return "toolarge", 0
    return "down", 20  # 5xx, timeouts, connection problems


def extras_for(model, mode):
    if "gpt-oss" in model:
        return {"reasoning_effort": MODE_SETTINGS[mode]["reasoning"]}
    return {"reasoning_format": "hidden"}  # keep qwen-style thinking out of the answer


def ctx_limit_for(entry):
    return min(CLAUDE_CONTEXT_CHARS if entry["provider"] == "anthropic" else GROQ_CONTEXT_CHARS, MAX_MSG_CHARS * 2)


ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


def _clean_images(raw):
    """Keep at most 4 well-formed images (allowed type + base64 data). Anything else is dropped."""
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:4]:
        if (isinstance(item, dict) and item.get("mime") in ALLOWED_IMAGE_TYPES
                and isinstance(item.get("data"), str) and 0 < len(item["data"]) <= 8_000_000):
            out.append({"mime": item["mime"], "data": item["data"]})
    return out


def build_history(raw, ctx_limit, label="this model"):
    """Validate and trim the chat history. Returns (messages, error_text)."""
    if not isinstance(raw, list):
        return None, "bad request"
    msgs = []
    for m in raw[-MAX_MESSAGES:]:
        if isinstance(m, dict) and m.get("role") in ("user", "assistant"):
            msgs.append({"role": m["role"], "content": str(m.get("content", ""))})
    if not msgs or msgs[-1]["role"] != "user" or not msgs[-1]["content"].strip():
        return None, "bad request"
    msgs[-1]["images"] = _clean_images(raw[-1].get("images")) if isinstance(raw[-1], dict) else []
    last = len(msgs[-1]["content"])
    if last > MAX_MSG_CHARS or last > ctx_limit:
        cap = min(MAX_MSG_CHARS, ctx_limit)
        hint = " Pick a Claude model for the biggest files, or send" if ctx_limit < CLAUDE_CONTEXT_CHARS else " Send"
        return None, (f"That message is about {last // CHARS_PER_TOKEN:,} tokens, more than {label} can read at once "
                      f"(limit about {cap // CHARS_PER_TOKEN:,}).{hint} the file in parts or attach only the part you need.")
    for m in msgs[:-1]:
        if len(m["content"]) > MAX_MSG_CHARS:
            m["content"] = m["content"][:MAX_MSG_CHARS] + "\n[...earlier message shortened...]"
    total = sum(len(m["content"]) for m in msgs)
    while len(msgs) > 1 and total > ctx_limit:
        total -= len(msgs.pop(0)["content"])
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)
    return msgs, None


def _claude_messages(history):
    """Turn history into Anthropic message format; the last user message may carry images."""
    out = []
    for m in history:
        imgs = m.get("images") or []
        if imgs and m["role"] == "user":
            content = [{"type": "image", "source": {"type": "base64", "media_type": i["mime"], "data": i["data"]}} for i in imgs]
            content.append({"type": "text", "text": m["content"]})
            out.append({"role": "user", "content": content})
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


def _prompt_for(mode):
    if mode == "self":
        return BUILD_PROMPT
    return CODE_PROMPT if mode == "code" else SYSTEM_PROMPT


def stream_claude(entry, history, mode, out):
    """Stream a reply from a Claude model. No silent fallback: Claude costs money, so errors are shown."""
    cfg = MODE_SETTINGS[mode]
    for with_temperature in (True, False):
        sent = False
        try:
            kwargs = dict(model=entry["model"], max_tokens=cfg["max_tokens"], system=_prompt_for(mode), messages=_claude_messages(history))
            if with_temperature:
                kwargs["temperature"] = min(cfg["temperature"], 1.0)
            with claude.messages.stream(**kwargs) as stream:
                for text in stream.text_stream:
                    if text:
                        sent = True
                        out(text)
                try:
                    if stream.get_final_message().stop_reason == "max_tokens":
                        out(LENGTH_NOTE)
                except Exception:
                    pass
            if not sent:
                print(f"[{entry['model']}] empty: model returned no text")
                return f"[Error: {entry['label']} returned an empty reply. Please try again or choose another model.]"
            return None
        except (CLAUDE_ERRORS + (TypeError,)) as e:
            if sent:
                out("\n\n_(The reply was cut off. Please try again.)_")
                return None
            if with_temperature and "temperature" in str(e).lower():
                continue  # this SDK or model does not accept a custom temperature: retry without it
            kind, _ = classify(e)
            print(f"[{entry['model']}] {kind}: {str(e)[:200]}")
            if kind == "toolarge" or "too long" in str(e).lower() or "too large" in str(e).lower():
                return f"[Error: That is more than {entry['label']} can read at once. Send the file in parts or attach only the part you need.]"
            if "credit" in str(e).lower():
                return "[Error: The Anthropic account is out of credit. Add credit at console.anthropic.com, or pick a free model.]"
            return {
                "auth": "[Error: The Anthropic API key was rejected. Check ANTHROPIC_API_KEY and restart the server.]",
                "busy": f"[Error: {entry['label']} is busy right now. Try again in a minute, or switch to Dost Auto.]",
                "missing": f"[Error: Your Anthropic account cannot use {entry['label']}. Pick another Claude model.]",
            }.get(kind, f"[Error: {entry['label']} failed: {str(e)[:200]}]")


VISION_MODELS = [m.strip() for m in os.environ.get(
    "VISION_MODELS", "meta-llama/llama-4-scout-17b-16e-instruct,meta-llama/llama-4-maverick-17b-128e-instruct").split(",") if m.strip()]


def _openai_messages(history, mode):
    """Chat messages for Groq. The last user message may carry images, sent as image_url parts."""
    out = [{"role": "system", "content": _prompt_for(mode)}]
    for m in history:
        imgs = m.get("images") or []
        if imgs and m["role"] == "user":
            content = [{"type": "image_url", "image_url": {"url": f"data:{i['mime']};base64,{i['data']}"}} for i in imgs]
            content.append({"type": "text", "text": m["content"]})
            out.append({"role": "user", "content": content})
        else:
            out.append({"role": m["role"], "content": m["content"]})
    return out


def stream_reply(history, mode, out, entry=None):
    """Stream a reply through out(). Free models fall back to the next one on busy/missing/down errors.
    Messages with images go to the vision models. Returns None on success, or an error message to show the user."""
    entry = entry or CATALOG["auto"]
    if entry["provider"] == "anthropic":
        return stream_claude(entry, history, mode, out)
    cfg = MODE_SETTINGS[mode]
    has_images = any(m.get("images") for m in history)
    if has_images and not VISION_MODELS:
        return "[Error: No image-reading model is set on this server. Ask the owner to set VISION_MODELS, or pick a Claude model.]"
    pool = VISION_MODELS if has_images else MODELS
    now = time.time()
    with _cooldown_lock:
        ready = [m for m in pool if _cooldown.get(m, 0) <= now] or sorted(pool, key=lambda m: _cooldown.get(m, 0))
    if has_images:
        chain = ready
    else:
        chain = ([entry["model"]] + [m for m in ready if m != entry["model"]]) if entry["model"] in ready else ready
    messages = _openai_messages(history, mode)
    last_kind = None
    for model in chain:
        for with_extras in (True, False):
            sent = False
            cut = False
            try:
                kwargs = dict(model=model, messages=messages, max_tokens=cfg["max_tokens"],
                              temperature=cfg["temperature"], stream=True)
                if with_extras:
                    kwargs["extra_body"] = extras_for(model, mode)
                for chunk in client.chat.completions.create(**kwargs):
                    if chunk.choices:
                        text = chunk.choices[0].delta.content or ""
                        if getattr(chunk.choices[0], "finish_reason", None) == "length":
                            cut = True
                        if text:
                            sent = True
                            out(text)
                if not sent:
                    print(f"[{model}] empty: model returned no text")
                    last_kind = "empty"
                    break  # try the next model
                if cut:
                    out(LENGTH_NOTE)
                return None
            except OpenAIError as e:
                if sent:
                    out("\n\n_(The reply was cut off. Please try again.)_")
                    return None
                kind, seconds = classify(e)
                if kind == "bad" and with_extras:
                    continue  # this model rejected the extra settings: retry it without them
                print(f"[{model}] {kind}: {str(e)[:200]}")
                if kind == "auth":
                    return "[Error: The server's Groq API key was rejected. Create a new key at console.groq.com/keys and restart the server.]"
                if seconds:
                    cool_down(model, seconds)
                last_kind = kind
                break  # try the next model
    if last_kind == "toolarge":
        return ("[Error: The file exceeds the context or request-size limits of the configured free models. "
                "Choose a larger-context model, or send smaller sections.]")
    if last_kind == "busy":
        return "[Error: Dost is very busy right now. Please try again in a minute.]"
    if last_kind == "empty":
        return "[Error: The AI service returned an empty reply. Please try again or choose another model.]"
    if has_images:
        return "[Error: The image models could not read this. Try again in a moment, or pick a Claude model.]"
    return "[Error: Dost could not reach its AI service. Please try again in a moment.]"


# ---------------------------------------------------------------- sessions
def make_session(user):
    payload = dict(user, exp=int(time.time()) + SESSION_DAYS * 86400)
    raw = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    sig = hmac.new(SECRET, raw.encode(), hashlib.sha256).hexdigest()
    return f"{raw}.{sig}"


def read_session(token):
    try:
        raw, sig = token.rsplit(".", 1)
        expected = hmac.new(SECRET, raw.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
        if data.get("exp", 0) < time.time():
            return None
        return {k: data.get(k, "") for k in ("sub", "name", "email", "picture")}
    except Exception:
        return None


def parse_cookies(header):
    """Read the Cookie header by hand. Python's SimpleCookie gives up at the first cookie it
    dislikes (Google's g_state cookie contains quotes/braces), which hid our session cookie."""
    jar = {}
    for part in (header or "").split(";"):
        key, sep, val = part.strip().partition("=")
        if sep and key:
            jar[key] = val.strip()
    return jar


def cookie_header(token, max_age):
    secure = "; Secure" if PUBLIC_URL.startswith("https://") else ""
    return f"dost_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}"


def verify_google(credential):
    """Ask Google to validate the sign-in token, then check it was made for this app."""
    url = "https://oauth2.googleapis.com/tokeninfo?" + urllib.parse.urlencode({"id_token": credential})
    with urllib.request.urlopen(url, timeout=10) as r:
        info = json.loads(r.read())
    if info.get("aud") != GOOGLE_CLIENT_ID:
        raise ValueError("token was issued for a different client id")
    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise ValueError("bad issuer")
    if int(info.get("exp", 0)) < time.time():
        raise ValueError("token expired")
    if str(info.get("email_verified")).lower() != "true":
        raise ValueError("email not verified")
    return {
        "sub": info["sub"],
        "name": info.get("name") or info.get("email", "User"),
        "email": info.get("email", ""),
        "picture": info.get("picture", ""),
    }


# -------------------------------------------------------------------- page
PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dost - Your AI friend</title>
<link rel="icon" type="image/png" href="/dost-ai-icon.png">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=Newsreader:wght@400;500&display=swap" rel="stylesheet">
<style>
:root{color-scheme:dark;--bg:#0a0c13;--side:#0e111a;--panel:#131723;--panel2:#1a1f2e;--border:rgba(255,255,255,.08);--text:#eceef5;--muted:#8d95a8;--accent:#7c5cff;--accent2:#2dd4ff;--grad:linear-gradient(135deg,#7c5cff 0%,#3b82f6 55%,#2dd4ff 100%);--code:#0b0e16;--shadow:0 10px 40px rgba(0,0,0,.45);--danger:#ff7b7b}
@media(prefers-color-scheme:light){:root{color-scheme:light;--bg:#f3f4fa;--side:#ffffff;--panel:#ffffff;--panel2:#eef0f7;--border:rgba(20,25,50,.1);--text:#161a28;--muted:#667085;--code:#12151f;--shadow:0 10px 40px rgba(30,40,90,.12)}}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:var(--bg);color:var(--text);font-family:Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased}
[hidden]{display:none!important}
button{font:inherit;color:inherit;cursor:pointer;border:0;background:none}
::-webkit-scrollbar{width:10px;height:10px}::-webkit-scrollbar-thumb{background:var(--border);border-radius:10px;border:2px solid transparent;background-clip:content-box}

/* ---------- login ---------- */
.logo{width:58px;height:58px;border-radius:17px;display:grid;place-items:center;margin:0 auto 20px;overflow:hidden}
.logo img,.bot-ava img{display:block;width:100%;height:100%;object-fit:contain}
#login{position:fixed;inset:0;overflow-y:auto;display:flex;padding:24px}
.bg{position:fixed;inset:0;overflow:hidden;pointer-events:none}
.blob{position:absolute;border-radius:50%;filter:blur(90px);opacity:.5;animation:float 14s ease-in-out infinite}
.b1{width:460px;height:460px;background:#7c5cff;top:-150px;left:-110px}
.b2{width:420px;height:420px;background:#2dd4ff;bottom:-170px;right:-90px;animation-delay:-5s;opacity:.35}
.b3{width:320px;height:320px;background:#ec4899;top:38%;left:52%;animation-delay:-9s;opacity:.2}
@keyframes float{50%{transform:translate(40px,30px) scale(1.1)}}
.grid{position:absolute;inset:0;background-image:linear-gradient(var(--border) 1px,transparent 1px),linear-gradient(90deg,var(--border) 1px,transparent 1px);background-size:56px 56px;-webkit-mask-image:radial-gradient(ellipse 70% 60% at 50% 45%,#000,transparent);mask-image:radial-gradient(ellipse 70% 60% at 50% 45%,#000,transparent)}
.lwrap{position:relative;width:100%;max-width:1060px;margin:auto;display:grid;grid-template-columns:1.1fr .9fr;gap:64px;align-items:center}
.lbrand{display:flex;align-items:center;gap:12px;font-weight:700;font-size:22px;letter-spacing:-.01em;margin-bottom:38px}
.lbrand .logo{width:42px;height:42px;font-size:21px;border-radius:13px;margin:0;box-shadow:0 8px 24px rgba(124,92,255,.45)}
.lhero h1{margin:0 0 18px;font-size:clamp(36px,4.8vw,56px);line-height:1.06;letter-spacing:-.035em;font-weight:800}
.gt{background:var(--grad);-webkit-background-clip:text;background-clip:text;color:transparent}
.lead{margin:0 0 28px;max-width:480px;color:var(--muted);font-size:17px;line-height:1.65}
.feats{list-style:none;margin:0 0 36px;padding:0;display:grid;gap:14px}
.feats li{display:flex;align-items:center;gap:13px;font-size:15.5px}
.feats .ic{width:36px;height:36px;border-radius:11px;display:grid;place-items:center;background:rgba(124,92,255,.15);color:var(--accent);flex:none}
.preview{max-width:440px;padding:16px;border-radius:20px;background:var(--panel);background:color-mix(in srgb,var(--panel) 70%,transparent);border:1px solid var(--border);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);display:grid;gap:12px;box-shadow:var(--shadow)}
.pm{font-size:14px;line-height:1.55;animation:rise .6s ease both}
.pm.u{justify-self:end;max-width:85%;background:var(--grad);color:#fff;padding:9px 14px;border-radius:16px 16px 4px 16px;animation-delay:.5s}
.pm.b{display:flex;gap:10px;align-items:flex-start;animation-delay:1.1s}
.pm.b .bot-ava{width:28px;height:28px;border-radius:9px;font-size:13px}
.pm.b p{margin:0;padding-top:3px;color:var(--text)}
.lcard{position:relative;padding:38px 34px 28px;border-radius:28px;background:var(--panel);background:color-mix(in srgb,var(--panel) 82%,transparent);border:1px solid var(--border);-webkit-backdrop-filter:blur(22px);backdrop-filter:blur(22px);box-shadow:0 30px 80px -24px rgba(124,92,255,.4),var(--shadow);animation:rise .55s ease both}
.lcard .mlogo{display:none}
.lcard h2{margin:0 0 6px;font-size:27px;letter-spacing:-.02em}
.lcard .sub{margin:0 0 26px;color:var(--muted);font-size:15px;line-height:1.55}
#gbtn{display:flex;justify-content:center;min-height:44px}
.or{display:flex;align-items:center;gap:12px;margin:20px 0;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.09em}
.or:before,.or:after{content:"";flex:1;height:1px;background:var(--border)}
#guestName{width:100%;padding:13px 15px;margin-bottom:10px;border-radius:14px;border:1px solid var(--border);background:var(--bg);color:var(--text);font:inherit;font-size:15px;outline:0;transition:border-color .2s,box-shadow .2s}
#guestName::placeholder{color:var(--muted)}
#guestName:focus{border-color:rgba(124,92,255,.75);box-shadow:0 0 0 4px rgba(124,92,255,.16)}
.primary{width:100%;padding:13px 16px;border-radius:14px;background:var(--grad);color:#fff;font-weight:600;box-shadow:0 8px 26px rgba(124,92,255,.4);transition:transform .15s,filter .15s}
.primary:hover{filter:brightness(1.08);transform:translateY(-1px)}
.err-msg{color:var(--danger);font-size:13.5px;margin-top:14px;text-align:center}
.fine{margin-top:22px;font-size:12px;color:var(--muted);text-align:center;line-height:1.55}
@media(max-width:980px){
  .lwrap{grid-template-columns:1fr;max-width:430px;gap:0}
  .lhero{display:none}
  .lcard{padding:30px 24px 24px}
  .lcard .mlogo{display:grid;width:48px;height:48px;font-size:24px;margin:0 0 18px}
}

/* ---------- app layout ---------- */
#app{display:grid;grid-template-columns:320px 1fr;height:100vh;height:100dvh}
.sidebar{background:var(--side);border-right:1px solid var(--border);display:flex;flex-direction:column;min-height:0;z-index:30;transition:transform .25s ease}
.brand{display:flex;align-items:center;gap:11px;padding:18px 18px 8px;font-weight:700;font-size:19px;letter-spacing:-.01em}
.brand .logo{width:34px;height:34px;font-size:18px;border-radius:10px;margin:0;box-shadow:none}
.newchat{margin:12px 14px 8px;padding:11px 14px;border-radius:13px;background:var(--grad);color:#fff;font-weight:600;display:flex;align-items:center;gap:8px;justify-content:center;box-shadow:0 6px 22px rgba(124,92,255,.35);transition:transform .15s,filter .15s}
.newchat:hover{filter:brightness(1.08);transform:translateY(-1px)}
.label{padding:14px 20px 6px;font-size:11.5px;text-transform:uppercase;letter-spacing:.08em;color:var(--muted);font-weight:600}
.list{flex:1;overflow-y:auto;padding:2px 10px 10px}
.item{display:flex;align-items:center;gap:6px;padding:10px 12px;border-radius:11px;color:var(--muted);cursor:pointer;font-size:14px;transition:background .15s,color .15s}
.item:hover,.item.active{background:var(--panel2);color:var(--text)}
.item.active{box-shadow:inset 3px 0 0 var(--accent)}
.item span{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.del{opacity:0;padding:4px;border-radius:7px;color:var(--muted);display:grid;place-items:center}
.item:hover .del{opacity:1}.del:hover{color:var(--danger);background:rgba(255,123,123,.12)}
.userbar{display:flex;align-items:center;gap:10px;padding:12px 14px;border-top:1px solid var(--border)}
.ava{width:38px;height:38px;border-radius:50%;object-fit:cover;background:var(--grad);display:grid;place-items:center;color:#fff;font-weight:700;flex:none;overflow:hidden}
.uinfo{min-width:0;flex:1}
.uname{font-size:14px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.umail{font-size:12px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.signout{padding:9px;border-radius:11px;color:var(--muted);display:grid;place-items:center}
.signout:hover{background:var(--panel2);color:var(--text)}
/* sidebar v2 */
.sb-head{display:flex;align-items:center;justify-content:space-between;padding-right:10px}
.sb-x{display:none;padding:9px;border-radius:50%;color:var(--text)}
.search{display:flex;align-items:center;gap:10px;margin:6px 14px 10px;padding:0 14px;height:44px;border-radius:14px;background:var(--panel2);color:var(--muted);border:1px solid transparent}
.search:focus-within{border-color:rgba(124,92,255,.55);color:var(--text)}
.search input{flex:1;min-width:0;background:none;border:0;outline:0;color:var(--text);font:inherit;font-size:15px;height:100%}
.search input::-webkit-search-cancel-button{display:none}
.nav{display:grid;padding:0 8px}
.navrow{display:flex;align-items:center;gap:14px;padding:12px 12px;border-radius:12px;font-size:15.5px;color:var(--text);text-align:left;background:none;border:0;cursor:pointer}
.navrow svg{flex:none;color:var(--text);opacity:.9}.navrow:hover{background:var(--panel2)}
.navrow[hidden]{display:none}
.recents{display:flex;align-items:center;justify-content:space-between;padding:16px 16px 4px 20px}
.recl{display:flex;align-items:center;gap:6px;color:var(--muted);font-size:14px;background:none;border:0;cursor:pointer;padding:2px 0}
.recl svg{transition:transform .2s}.recl[aria-expanded=false] svg{transform:rotate(-90deg)}
.iconbtn{padding:8px;border-radius:10px;color:var(--muted);display:grid;place-items:center;background:none;border:0;cursor:pointer}
.iconbtn:hover,.iconbtn.on{background:var(--panel2);color:var(--text)}
.list{padding:2px 8px 10px}.list[hidden]{display:none}
.item{position:relative;padding:11px 8px 11px 12px;color:var(--text);font-size:15px;border-radius:12px;min-height:44px}
.item.active{box-shadow:none;background:var(--panel2)}
.item .tag{flex:none}
.more{padding:6px;border-radius:8px;color:var(--muted);display:grid;place-items:center;opacity:0;flex:none;background:none;border:0;cursor:pointer}
.item:hover .more,.item.active .more,.more.open{opacity:1}.more:hover{background:var(--panel);color:var(--text)}
.nochats{padding:14px 20px;color:var(--muted);font-size:14px}
.userwrap{position:relative;border-top:1px solid var(--border)}
.userbar{display:flex;align-items:center;gap:12px;width:100%;padding:14px 16px;border:0;border-top:0;background:none;color:var(--text);cursor:pointer;text-align:left}
.userbar:hover{background:var(--panel2)}.userbar svg{color:var(--muted);flex:none}
.userbar .uinfo{font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.uplan{color:var(--muted)}.uplan i{font-style:normal}
.pop{position:fixed;z-index:60;min-width:190px;background:var(--panel);border:1px solid var(--border);border-radius:14px;box-shadow:var(--shadow);padding:6px}
.pop[hidden]{display:none}.pop.up{position:absolute;left:10px;right:10px;bottom:calc(100% + 6px)}
.pop-row{display:flex;align-items:center;gap:10px;width:100%;padding:10px 12px;border-radius:9px;font-size:14.5px;color:var(--text);background:none;border:0;cursor:pointer;text-align:left}
.pop-row:hover{background:var(--panel2)}.pop-row.dng{color:var(--danger)}.pop-row.dng:hover{background:rgba(255,123,123,.12)}
.pop-info{padding:8px 12px;font-size:13px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;border-bottom:1px solid var(--border);margin-bottom:4px}

.main{display:flex;flex-direction:column;min-width:0;min-height:0;background:radial-gradient(900px 420px at 50% -8%,rgba(124,92,255,.14),transparent 60%),var(--bg)}
.top{display:flex;align-items:center;gap:10px;padding:14px 22px;border-bottom:1px solid var(--border)}
.menu{display:none;padding:7px;border-radius:9px;color:var(--muted)}
.ttl{font-weight:600;flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.badge{font-size:12px;color:var(--muted);border:1px solid var(--border);padding:5px 11px;border-radius:999px;display:flex;align-items:center;gap:7px}
.badge:before{content:"";width:7px;height:7px;border-radius:50%;background:#34d399;box-shadow:0 0 8px #34d399}
#messages{flex:1;overflow-y:auto;display:flex;flex-direction:column}
.inner{width:100%;max-width:790px;margin:0 auto;padding:26px 22px 12px;display:flex;flex-direction:column;gap:24px}
.row{display:flex;gap:13px;animation:rise .28s ease both}
@keyframes rise{from{opacity:0;transform:translateY(8px)}}
.row.user{justify-content:flex-end}
.bot-ava{width:34px;height:34px;border-radius:11px;display:grid;place-items:center;flex:none;overflow:hidden}
.bubble{line-height:1.7;font-size:15.5px;overflow-wrap:anywhere;min-width:0}
.user .bubble{background:var(--grad);color:#fff;padding:12px 18px;border-radius:20px 20px 5px 20px;white-space:pre-wrap;max-width:82%;box-shadow:0 8px 24px rgba(80,90,255,.25)}
.bot .bubble{flex:1;padding-top:4px}
.bubble.err{color:var(--danger)}
.typing{display:inline-flex;gap:5px;padding:10px 0}
.typing i{width:8px;height:8px;border-radius:50%;background:var(--muted);animation:bounce 1.2s infinite}
.typing i:nth-child(2){animation-delay:.15s}.typing i:nth-child(3){animation-delay:.3s}
@keyframes bounce{0%,60%,100%{transform:translateY(0);opacity:.4}30%{transform:translateY(-6px);opacity:1}}

.md p{margin:0 0 .85em}.md p:last-child{margin-bottom:0}
.md h2,.md h3,.md h4,.md h5{margin:1.1em 0 .5em;line-height:1.3;letter-spacing:-.01em}
.md h2{font-size:1.35em}.md h3{font-size:1.2em}.md h4,.md h5{font-size:1.05em}
.md ul,.md ol{margin:.2em 0 .9em;padding-left:1.4em}.md li{margin:.25em 0}.md li::marker{color:var(--accent)}
.md a{color:var(--accent2);text-decoration:none}.md a:hover{text-decoration:underline}
.md hr{border:0;border-top:1px solid var(--border);margin:1.2em 0}
.md code{background:var(--panel2);border:1px solid var(--border);padding:.12em .4em;border-radius:6px;font-family:"JetBrains Mono",Consolas,Menlo,monospace;font-size:.88em}
.code{margin:.4em 0 1em;border-radius:14px;overflow:hidden;background:var(--code);border:1px solid rgba(255,255,255,.08)}
.code-head{display:flex;justify-content:space-between;align-items:center;padding:8px 14px;background:rgba(255,255,255,.05);font-size:12px;color:#9aa3b8}
.copy{font-size:12px;color:#c3c9d8;padding:3px 10px;border-radius:7px;border:1px solid rgba(255,255,255,.12)}
.copy:hover{background:rgba(255,255,255,.1)}
.code pre{margin:0;padding:14px 16px;overflow-x:auto}
.md .code code{background:none;border:0;padding:0;color:#e6e8f0;font-size:13.5px;line-height:1.6}

.empty{margin:auto;text-align:center;padding:30px 22px;max-width:680px;width:100%;animation:rise .4s ease both}
.empty .logo{width:68px;height:68px;font-size:34px;border-radius:20px}
.empty h2{margin:0 0 8px;font-size:30px;letter-spacing:-.02em}
.empty p{margin:0 0 28px;color:var(--muted)}
.suggestion-tools{display:flex;justify-content:flex-end;margin:-14px 0 8px}
.suggestion-refresh{display:flex;align-items:center;gap:7px;padding:7px 10px;border-radius:9px;background:transparent;color:var(--muted);font:inherit;font-size:13px;cursor:pointer;transition:background .15s,color .15s}
.suggestion-refresh:hover{background:var(--panel2);color:var(--text)}
.suggestion-refresh svg{width:16px;height:16px}
.chips{display:grid;grid-template-columns:1fr 1fr;gap:10px;text-align:left}
.chip{padding:14px 16px;border-radius:15px;background:var(--panel);border:1px solid var(--border);font-size:14px;line-height:1.45;transition:transform .15s,border-color .15s,background .15s}
.chip b{display:block;font-size:13px;margin-bottom:3px}
.chip span{color:var(--muted)}
.chip:hover{transform:translateY(-2px);border-color:rgba(124,92,255,.6);background:var(--panel2)}

.composer{padding:8px 22px 18px}
.box{max-width:790px;margin:0 auto;display:flex;align-items:center;gap:6px;background:var(--panel);border:1px solid var(--border);border-radius:28px;padding:8px 10px;box-shadow:var(--shadow);transition:border-color .2s,box-shadow .2s}
.box:focus-within{border-color:rgba(124,92,255,.75);box-shadow:0 0 0 4px rgba(124,92,255,.16),var(--shadow)}
textarea{flex:1;resize:none;border:0;outline:0;background:transparent;color:var(--text);font:inherit;font-size:15.5px;line-height:1.55;padding:9px 0;max-height:190px}
textarea::placeholder{color:var(--muted)}
.ibtn{width:38px;height:38px;border-radius:50%;display:grid;place-items:center;flex:none;color:var(--muted);transition:background .15s,color .15s}
.ibtn:hover{background:var(--panel2);color:var(--text)}
.ibtn.rec{color:#fff;background:#ef4444;animation:pulse 1.2s infinite}
@keyframes pulse{50%{opacity:.6}}
.send{width:36px;height:36px;border-radius:50%;background:var(--text);color:var(--bg);display:grid;place-items:center;flex:none;transition:transform .15s,opacity .15s}
.send:not(:disabled):hover{transform:scale(1.06)}
.send:disabled{opacity:.25;cursor:default}
.foot{text-align:center;color:var(--muted);font-size:12px;margin-top:4px;opacity:.8}
.overlay{display:none}

.seg{display:flex;padding:3px;border-radius:12px;background:var(--panel2);border:1px solid var(--border);gap:2px;flex:none}
.seg button{padding:6px 14px;border-radius:9px;font-size:13px;font-weight:600;color:var(--muted);transition:background .15s,color .15s}
.seg button:hover:not(:disabled):not(.on){color:var(--text)}
.seg button.on{background:var(--grad);color:#fff;box-shadow:0 4px 14px rgba(124,92,255,.35)}
.seg button:disabled{cursor:default;opacity:.7}
.tag{font-size:10px;font-weight:700;letter-spacing:.04em;padding:2px 6px;border-radius:6px;background:rgba(124,92,255,.18);color:var(--accent);flex:none;text-transform:uppercase}
.tc{color:#6b7690;font-style:italic}.ts{color:#8fe3a1}.tn{color:#ffb86b}.tk{color:#c792ff}.tf{color:#6cb6ff}
body.code-mode .badge:before{background:#c792ff;box-shadow:0 0 8px #c792ff}
.pick{max-width:790px;margin:8px auto 0;display:flex;align-items:center;justify-content:center;gap:10px;color:var(--muted);font-size:12.5px}
.pick label{display:none}
#modelSel{appearance:none;-webkit-appearance:none;background:transparent url('data:image/svg+xml,%3Csvg xmlns=%22http://www.w3.org/2000/svg%22 width=%2212%22 height=%2212%22 viewBox=%220 0 24 24%22 fill=%22none%22 stroke=%22%238d95a8%22 stroke-width=%222.6%22 stroke-linecap=%22round%22 stroke-linejoin=%22round%22%3E%3Cpath d=%22M6 9l6 6 6-6%22/%3E%3C/svg%3E') no-repeat right 6px center;color:var(--text);border:1px solid transparent;border-radius:10px;padding:4px 26px 4px 8px;font:inherit;font-size:13px;max-width:100%;cursor:pointer;outline:0;transition:border-color .2s,box-shadow .2s}
#modelSel:focus-visible{border-color:rgba(124,92,255,.75);box-shadow:0 0 0 3px rgba(124,92,255,.16)}
#modelSel:disabled{opacity:.6;cursor:default}
#modelSel option,#modelSel optgroup{background:var(--panel);color:var(--text)}
#uname{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.uname{display:flex;align-items:center;gap:7px}
.tag.own{background:rgba(52,211,153,.18);color:#34d399}
.tag.prm{background:rgba(251,191,36,.18);color:#fbbf24}
.side-actions{padding:0 14px 10px;display:grid;gap:8px}
.sidebtn{padding:10px 12px;border-radius:12px;border:1px solid rgba(124,92,255,.5);background:rgba(124,92,255,.1);font-weight:600;font-size:13.5px;transition:background .15s,transform .15s}
.sidebtn:hover{background:rgba(124,92,255,.2);transform:translateY(-1px)}
.linkbtn{margin-left:auto;color:var(--accent);font-size:12.5px;font-weight:600;padding:5px 8px;border-radius:8px}
.linkbtn:hover{background:var(--panel2)}
dialog{border:1px solid var(--border);border-radius:20px;background:var(--panel);color:var(--text);padding:0;width:min(440px,92vw)}
dialog.wide{width:min(760px,94vw)}
.plans{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:10px}
.plan{position:relative;border:1px solid var(--border);border-radius:18px;padding:20px;background:var(--panel2);display:flex;flex-direction:column}
.plan.pro{border-color:rgba(124,92,255,.8);box-shadow:0 0 0 3px rgba(124,92,255,.15),0 18px 40px rgba(124,92,255,.15)}
.plan h4{margin:0;font-size:17px}
.plan .sub{color:var(--muted);font-size:13px;margin-top:2px}
.plan .price{font-size:34px;font-weight:700;margin:14px 0 2px;letter-spacing:-.02em}
.plan .price small{font-size:14px;font-weight:500;color:var(--muted)}
.plan ul{list-style:none;padding:0;margin:14px 0 18px;flex:1;font-size:13.5px;color:var(--muted)}
.plan li{padding:4px 0 4px 24px;position:relative}
.plan li:before{content:'\2713';position:absolute;left:0;color:#34d399;font-weight:700}
.plan .badge{position:absolute;top:-11px;right:16px;background:var(--grad);color:#fff;font-size:11px;font-weight:700;padding:3px 10px;border-radius:99px}
.plan .cur{text-align:center;padding:10px;border-radius:12px;border:1px solid var(--border);color:var(--muted);font-size:14px}
.toast{position:fixed;left:50%;bottom:28px;transform:translate(-50%,20px);background:var(--text);color:var(--bg);padding:10px 18px;border-radius:12px;font-size:14px;opacity:0;pointer-events:none;transition:.25s;z-index:99;max-width:90vw}
.toast.show{opacity:1;transform:translate(-50%,0)}
.co{display:grid;grid-template-columns:1.1fr .9fr;gap:22px;align-items:start}
.co h5{margin:18px 0 8px;font-size:14px}
.opts{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.opt{display:flex;gap:10px;text-align:left;border:1px solid var(--border);border-radius:14px;padding:12px;background:var(--panel2);cursor:pointer;width:100%}
.opt.sel{border-color:#5b8cff;background:rgba(91,140,255,.14)}
.opt i{width:18px;height:18px;border-radius:50%;border:2px solid var(--muted);flex:none;margin-top:2px;position:relative}
.opt.sel i{border-color:#5b8cff}.opt.sel i:after{content:'';position:absolute;inset:3px;border-radius:50%;background:#5b8cff}
.opt b{display:block;font-size:14.5px}.opt span{display:block;color:var(--muted);font-size:12.5px}.opt em{font-style:normal;font-weight:600;font-size:13.5px;display:block;margin-top:4px}
.secure{border:1px dashed var(--border);border-radius:12px;padding:12px 14px;color:var(--muted);font-size:13px;line-height:1.55}
.sum{border:1px solid var(--border);border-radius:20px;padding:20px;background:var(--panel2)}
.sum h4{margin:0 0 14px;font-size:22px}
.sum .row{display:flex;justify-content:space-between;color:var(--muted);font-size:13.5px;padding:4px 0}
.sum .row.tot{color:var(--text);font-weight:700;border-top:1px solid var(--border);margin-top:8px;padding-top:12px}
.sum label{display:flex;gap:10px;font-size:12.5px;color:var(--muted);margin:16px 0;line-height:1.5;cursor:pointer}
.sum label input{margin-top:3px;flex:none}
.sum .primary:disabled{opacity:.4;cursor:not-allowed}
@media(max-width:700px){.plans,.co,.opts{grid-template-columns:1fr}}
.dlg-dummy{margin:0;box-shadow:var(--shadow)}
.tray{max-width:790px;margin:0 auto 8px;display:flex;gap:10px;flex-wrap:wrap}
.achips{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.uwrap{display:flex;flex-direction:column;align-items:flex-end;gap:8px;max-width:82%}
.uwrap .bubble{max-width:100%}
.adlg{width:100%;min-height:260px;max-height:60vh;resize:vertical;padding:12px;border-radius:12px;border:1px solid var(--border);background:var(--bg);color:var(--text);font:13px/1.5 Consolas,Menlo,monospace}
.drop{outline:2px dashed var(--accent);outline-offset:-6px}
.achip{position:relative;display:flex;align-items:center;gap:12px;min-width:190px;max-width:270px;padding:10px 16px 10px 10px;border-radius:16px;background:var(--panel);border:1px solid var(--border);color:var(--text);text-align:left}
.achip.paste{padding-left:16px}
.fico{position:relative;flex:none;width:44px;height:52px;border-radius:10px;background:var(--panel2);border:1px solid var(--border)}
.fico:before{content:"";position:absolute;left:9px;top:9px;width:24px;height:3px;border-radius:2px;background:rgba(141,149,168,.6);box-shadow:0 7px 0 rgba(141,149,168,.6)}
.fico:after{content:"";position:absolute;left:9px;top:23px;width:14px;height:3px;border-radius:2px;background:rgba(141,149,168,.6)}
.fext{position:absolute;left:8px;bottom:6px;font-size:11px;font-weight:700;letter-spacing:.03em;text-transform:uppercase;color:var(--muted)}
.atxt{min-width:0;flex:1}
.atitle{font-size:15px;font-weight:500;line-height:1.3;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.asub{font-size:13px;color:var(--muted);line-height:1.3;margin-top:2px}
.aedit{flex:none;width:28px;height:28px;border-radius:8px;display:grid;place-items:center;background:var(--panel2);color:var(--muted)}
.aedit:hover{color:var(--text)}
.adel{position:absolute;top:-7px;right:-7px;width:22px;height:22px;border-radius:50%;background:var(--text);color:var(--bg);font-size:15px;line-height:1;display:grid;place-items:center}

dialog::backdrop{background:rgba(0,0,0,.55);backdrop-filter:blur(3px)}
.dlg-head{display:flex;align-items:center;justify-content:space-between;padding:18px 20px 6px}
.dlg-head h3{margin:0;font-size:18px}
.dlg-x{font-size:24px;line-height:1;color:var(--muted);padding:2px 8px;border-radius:8px}
.dlg-body{padding:6px 20px 20px;font-size:14.5px;line-height:1.6}
.dlg-body p{margin:8px 0}
.dlg-list{margin:8px 0;padding-left:1.2em;color:var(--muted)}
.dlg-small{font-size:12.5px;color:var(--muted)}
.dlg-warn{color:#fbbf24}
.dlg-btn{display:block;text-align:center;text-decoration:none;margin-top:14px}
.adm-form{display:grid;grid-template-columns:1fr auto auto;gap:8px;margin:8px 0}
.adm-form input,.adm-form select{padding:10px 12px;border-radius:12px;border:1px solid var(--border);background:var(--bg);color:var(--text);font:inherit;font-size:14px;min-width:0}
.adm-form .primary{width:auto;padding:10px 16px}
.adm-list{display:grid;gap:8px;margin-top:10px;max-height:260px;overflow-y:auto}
.adm-row{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:12px;background:var(--panel2)}
.adm-info{flex:1;min-width:0;display:grid}
.adm-info span{font-size:12px;color:var(--muted)}
.adm-info b{overflow:hidden;text-overflow:ellipsis;font-size:13.5px}
.adm-x{color:var(--danger);font-size:13px;padding:5px 9px;border-radius:8px}
.adm-x:hover{background:rgba(255,123,123,.12)}
.sidebar{background:var(--side);border-right-color:var(--border)}
.sb-head{justify-content:flex-start;gap:12px;padding:18px 16px 16px}
.sb-x{display:grid;padding:8px;border-radius:10px;color:var(--muted)}
.sb-x:hover{background:var(--panel2);color:var(--text)}
.brand{padding:0;gap:10px;font-size:18px}
.brand .logo{width:32px;height:32px;font-size:17px;border-radius:10px}
.search{margin:4px 14px 12px;padding:0 13px;height:42px;border-radius:12px;background:var(--panel2);color:var(--muted);border:1px solid var(--border);transition:border-color .2s,background .2s,color .2s}
.search:focus-within{background:var(--panel);border-color:rgba(124,92,255,.55);color:var(--text)}
.search input{font-size:14px}
.nav{padding:0 12px;gap:4px}
.navrow{padding:10px 12px;border-radius:11px;gap:12px;color:var(--text);font-size:14px;transition:background .15s,color .15s,transform .15s}
.navrow svg{color:var(--muted);transition:color .15s}
.navrow:hover{background:var(--panel2);color:var(--text)}
.navrow:hover svg{color:var(--accent2)}
#newChat{margin-bottom:5px;background:var(--grad);color:#fff;font-weight:600;box-shadow:0 5px 18px rgba(124,92,255,.22)}
#newChat svg{color:#fff}
#newChat:hover{filter:brightness(1.08);transform:translateY(-1px)}
.recents{padding:18px 16px 7px 20px}
.recl{color:var(--muted);font-size:12px;font-weight:700;letter-spacing:.07em;text-transform:uppercase}
.iconbtn{color:var(--muted)}
.iconbtn:hover,.iconbtn.on{background:var(--panel2);color:var(--text)}
.list{flex:1 1 auto;min-height:0;max-height:none;padding:2px 10px 8px}
.item{gap:0;padding:9px 8px;border-radius:10px;color:var(--muted);font-size:14px;min-height:40px;transition:background .15s,color .15s}
.item:hover{background:var(--panel2);color:var(--text)}
.item.active{background:rgba(124,92,255,.14);color:var(--text)}
.item .chat-dot{width:7px;height:7px;border:1px solid var(--muted);border-radius:50%;margin:0 12px 0 8px;flex:none;opacity:.8}
.item.active .chat-dot{border-color:var(--accent2);background:var(--accent2);box-shadow:0 0 8px rgba(45,212,255,.45)}
.more{color:var(--muted)}
.more:hover{background:var(--panel);color:var(--text)}
.viewall{align-self:flex-start;margin:0 12px 6px;padding:7px 10px;border-radius:8px;background:none;border:0;color:var(--muted);font:inherit;font-size:13px;cursor:pointer}
.viewall:hover{background:var(--panel2);color:var(--text)}
.side-spacer{flex:1;min-height:12px}
.userwrap{border-top-color:var(--border)}
.userbar{gap:10px;padding:13px 16px}
.userbar:hover{background:var(--panel2)}
.ava{width:34px;height:34px;font-size:14px}
.userbar .uinfo{display:flex;align-items:baseline;gap:4px}
@media(min-width:821px){
  body.sidebar-collapsed #app{grid-template-columns:0 1fr}
  body.sidebar-collapsed .sidebar{display:none}
  body.sidebar-collapsed .menu{display:block}
}
@media(max-width:820px){
  #app{grid-template-columns:1fr}
  .sidebar{position:fixed;inset:0 auto 0 0;width:min(86vw,340px);transform:translateX(-100%)}
  .sb-x{display:grid}.more{opacity:1}
  body.sb-open .sidebar{transform:none;box-shadow:var(--shadow)}
  body.sb-open .overlay{display:block;position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:20}
  .menu{display:block}.badge{display:none}
  .chips{grid-template-columns:1fr}
  .inner{padding:18px 14px 10px}.composer{padding:6px 12px 14px}.top{padding:12px 14px}
  .empty h2{font-size:25px}
}
/* ---------- start page + composer (Claude-style layout) ---------- */
.empty{max-width:640px;padding:30px 22px 10px}
.empty .logo{width:56px;height:56px;border-radius:17px;margin:0 auto 20px}
.empty h2{font-family:Newsreader,Georgia,"Times New Roman",serif;font-weight:400;font-size:clamp(32px,6vw,44px);letter-spacing:-.01em;line-height:1.15;margin:0 0 28px}
.empty p{margin:-14px 0 22px}
.pills{display:flex;flex-wrap:wrap;justify-content:center;gap:10px}
.pill{display:inline-flex;align-items:center;gap:9px;padding:10px 16px;border-radius:14px;background:var(--panel2);border:1px solid var(--border);color:var(--text);font-size:15px;transition:border-color .15s,background .15s,transform .15s}
.pill svg{flex:none;opacity:.85}
.pill:hover{border-color:rgba(124,92,255,.6);transform:translateY(-1px)}
.pill.on{background:rgba(124,92,255,.16);border-color:rgba(124,92,255,.75)}
.plist{margin:20px auto 0;max-width:580px;text-align:left;border-top:1px solid var(--border);animation:rise .25s ease both}
.prow{display:block;width:100%;text-align:left;padding:13px 8px;border-bottom:1px solid var(--border);color:var(--muted);font-size:14.5px;line-height:1.45;transition:color .15s,background .15s}
.prow:hover{color:var(--text);background:var(--panel2)}
.box{flex-direction:column;align-items:stretch;gap:4px;border-radius:26px;padding:14px 14px 10px 18px}
.box textarea{width:100%;min-height:30px;padding:2px 0 6px}
.tools{display:flex;align-items:center;gap:8px;min-width:0}
.tools .ibtn{margin-left:-8px}
.tools .seg{padding:2px}
.tools .seg button{padding:5px 12px;font-size:13px}
.tools #modelSel{flex:0 1 auto;min-width:0;max-width:240px;text-overflow:ellipsis;font-size:13.5px}
.tools .tsp{flex:1 1 0}
.pick{max-width:790px;margin:6px auto 0}
.pick[hidden]{display:none}
@media(max-width:560px){
  .tools{gap:5px}
  .tools .seg button{padding:5px 9px;font-size:12.5px}
  .tools #modelSel{max-width:30vw;font-size:12.5px;padding-left:4px}
}
/* files: downloads + svg previews */
.cbtns{display:flex;gap:6px}
.dl{font-size:12px;color:#c3c9d8;padding:3px 10px;border-radius:7px;border:1px solid rgba(255,255,255,.12)}
.dl:hover{background:rgba(255,255,255,.1)}
.svgprev{margin:.4em 0 .6em;padding:18px;border-radius:14px;background:var(--panel2);border:1px solid var(--border);display:flex;justify-content:center}
.svgprev img{max-width:100%;max-height:380px;height:auto}
.achip{transition:border-color .15s,transform .15s}
.achip:hover{border-color:rgba(124,92,255,.55);transform:translateY(-1px)}
.atag{color:var(--accent)}
/* + menu */
#plusBtn{width:36px;height:36px;border-radius:11px;background:var(--panel2);color:var(--text);border:1px solid var(--border);margin-left:-4px}
#plusBtn:hover,#plusBtn.on{background:var(--panel);border-color:rgba(124,92,255,.55)}
.plus-menu{position:fixed;z-index:70;width:270px;background:var(--panel);border:1px solid var(--border);border-radius:18px;box-shadow:var(--shadow);padding:8px}
.plus-menu[hidden]{display:none}
.plus-row{display:flex;align-items:center;gap:12px;width:100%;padding:10px 12px;border-radius:12px;font-size:15px;color:var(--text);text-align:left;background:none;border:0;cursor:pointer}
.plus-row:hover{background:var(--panel2)}
.plus-ico{display:grid;place-items:center;width:20px;color:var(--text);flex:none}
.plus-label{flex:1}
.plus-hint{font-size:12.5px;color:var(--muted)}
.plus-check{color:var(--accent2);display:grid;place-items:center}
.plus-sep{height:1px;background:var(--border);margin:6px 6px}
/* images */
.imgchip{width:auto;min-width:0;max-width:260px;padding:6px 14px 6px 6px}
.ithumb{width:56px;height:56px;object-fit:cover;border-radius:11px;flex:none;background:var(--panel2)}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
</style>
</head>
<body>

<section id="login" hidden>
  <div class="bg"><div class="blob b1"></div><div class="blob b2"></div><div class="blob b3"></div><div class="grid"></div></div>
  <div class="lwrap">
    <div class="lhero">
      <div class="lbrand"><div class="logo"><img src="/dost-ai-icon.png" alt=""></div>Dost</div>
      <h1>Your AI friend,<br><span class="gt">ready when you are.</span></h1>
      <p class="lead">Ask questions, write emails, learn new things or fix code. Dost speaks English, Urdu and Roman Urdu.</p>
      <ul class="feats">
        <li><span class="ic"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 3 14h9l-1 8 10-12h-9z"/></svg></span>Fast answers that stream in as they are written</li>
        <li><span class="ic"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg></span>Your chats are saved privately in your browser</li>
        <li><span class="ic"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M2 12h20M12 2a15 15 0 0 1 0 20 15 15 0 0 1 0-20"/></svg></span>Works in English, Urdu and Roman Urdu</li>
      </ul>
      <div class="preview" aria-hidden="true">
        <div class="pm u">Explain how the internet works like I am 12</div>
        <div class="pm b"><div class="bot-ava"><img src="/dost-ai-icon.png" alt=""></div><p>Think of it as a giant postal system for information. Every website has an address, and your device sends tiny letters to ask for pages<span class="typing"><i></i><i></i><i></i></span></p></div>
      </div>
    </div>
    <div class="lcard">
      <div class="logo mlogo"><img src="/dost-ai-icon.png" alt=""></div>
      <h2>Welcome to Dost</h2>
      <p class="sub">Sign in to start chatting. It only takes a second.</p>
      <div id="googleBox" hidden><div id="gbtn"></div></div>
      <div id="orRow" class="or" hidden><span>or</span></div>
      <div id="guestBox" hidden>
        <input id="guestName" type="text" maxlength="30" placeholder="Your name (optional)" autocomplete="nickname">
        <button id="guestBtn" class="primary" type="button">Continue as guest</button>
      </div>
      <div id="loginErr" class="err-msg" hidden></div>
      <div class="fine">Your chats stay in this browser. Dost can make mistakes, so double-check anything important.</div>
    </div>
  </div>
</section>

<div id="app" hidden>
  <aside class="sidebar">
    <div class="sb-head">
      <button id="sbClose" class="sb-x" type="button" aria-label="Collapse sidebar" title="Collapse sidebar"><svg width="21" height="21" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M4 6h16M4 12h16M4 18h16"/></svg></button>
      <div class="brand"><div class="logo"><img src="/dost-ai-icon.png" alt=""></div>Dost</div>
    </div>
    <nav class="nav">
      <button id="newChat" class="navrow" type="button" title="New chat"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>New</button>
    </nav>
    <label class="search"><svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.5-3.5"/></svg><input id="search" type="search" placeholder="Search" autocomplete="off" aria-label="Search chats"></label>
    <nav class="nav">
      <button id="upgradeBtn" class="navrow" type="button" hidden><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="11" width="14" height="9" rx="2"/><path d="M8 11V8a4 4 0 018 0v3"/></svg>Get Premium</button>
      <button id="adminBtn" class="navrow" type="button" hidden><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l8 3v6c0 4.5-3.2 8-8 9-4.8-1-8-4.5-8-9V6z"/></svg>Admin panel</button>
    </nav>
    <div class="recents">
      <button id="recBtn" class="recl" type="button" aria-expanded="true"><span id="recTxt">Chats</span><svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg></button>
      <button id="filterBtn" class="iconbtn" type="button" title="Show: all chats" aria-label="Filter chats"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M7 12h10M10 17h4"/></svg></button>
    </div>
    <div id="list" class="list"></div>
    <button id="viewAll" class="viewall" type="button" hidden>View all</button>
    <div class="side-spacer"></div>
    <div class="userwrap">
      <div id="userMenu" class="pop up" hidden>
        <div id="umail" class="pop-info"></div>
        <button id="signout" class="pop-row" type="button"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/></svg>Sign out</button>
      </div>
      <button id="userBtn" class="userbar" type="button" aria-haspopup="menu">
        <div id="uava" class="ava"></div>
        <div class="uinfo"><span id="uname"></span><span class="uplan"><i> &middot; </i><span id="uplan">Free</span></span></div>
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9l6 6 6-6"/></svg>
      </button>
    </div>
  </aside>
  <div id="ctx" class="pop" hidden></div>
  <div class="overlay" id="overlay"></div>
  <main class="main">
    <div class="top">
      <button id="menu" class="menu" type="button" aria-label="Menu">
        <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 6h16M4 12h16M4 18h16"/></svg>
      </button>
      <div id="ttl" class="ttl">Dost</div>
      <div id="badge" class="badge">Online</div>
    </div>
    <div id="messages"></div>
    <form id="form" class="composer" autocomplete="off">
      <div id="tray" class="tray" hidden></div>
      <div class="box">
        <textarea id="input" rows="1" placeholder="How can I help you today?"></textarea>
        <div class="tools">
          <button id="plusBtn" class="ibtn" type="button" title="Attach files" aria-label="Attach files"><svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg></button>
          <div class="seg" role="group" aria-label="Mode">
            <button id="modeChat" type="button" class="on">Chat</button>
            <button id="modeCode" type="button">&lt;/&gt; Code</button>
            <button id="modeSelf" type="button" hidden title="Owner only: Build and improve your projects">&#9881; Build</button>
          </div>
          <select id="modelSel" aria-label="Model"></select>
          <span class="tsp"></span>
          <button id="micBtn" class="ibtn" type="button" title="Dictate" aria-label="Dictate" hidden><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0014 0M12 18v3"/></svg></button>
          <button id="send" class="send" type="submit" disabled aria-label="Send"></button>
        </div>
      </div>
      <div class="pick" id="pickRow" hidden><button id="unlock" class="linkbtn" type="button" hidden>&#128274; Unlock premium models</button></div>
      <div id="foot" class="foot">Dost can make mistakes. Check important information.</div>
    </form>
  </main>
</div>

<dialog id="dlg"></dialog>

<script src="https://accounts.google.com/gsi/client" async defer onload="gsiReady()"></script>
<script>
const $ = s => document.querySelector(s);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
const esc = s => s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;').replace(/'/g,'&#39;');

const ICON_SEND = '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 7 7"/></svg>';
const ICON_STOP = '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2.5"/></svg>';
const ICON_TRASH = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/></svg>';

const SUGGESTIONS = [
  ['Explain simply', 'Explain how the internet works like I am 12'],
  ['Write for me', 'Draft a polite, general email asking for a deadline extension without including personal reasons'],
  ['Study tips', 'Mujhe study karne ke 5 asaan tips batao'],
  ['Brainstorm', 'Give me 5 creative names for a small coffee shop'],
  ['Plan a day', 'Create a sample daily plan with 3 priorities for a typical weekday'],
  ['Summarize', 'Summarize this example in 3 bullet points: Bees pollinate flowers while gathering nectar, helping many plants produce seeds and fruit.'],
  ['Learn a concept', 'Explain compound interest with a simple example'],
  ['Practice interview', 'Ask me 5 interview questions for a junior developer'],
  ['Quick recipe', 'Suggest 3 affordable vegetarian dinners'],
  ['Translate', "Translate 'I will see you tomorrow' into natural Roman Urdu"],
  ['Compare options', 'Compare taking the train and bus for a weekend trip by cost, comfort, and travel time'],
  ['Travel plan', 'Plan a sample one-day city trip with a museum, a garden, and local food'],
  ['Creative writing', 'Write a short, funny story about a lost umbrella'],
  ['Get organized', 'Turn these sample tasks into 3 priorities: tidy a desk, water houseplants, and read a chapter']
];

const CODE_SUGGESTIONS = [
  ['Write code', 'Write a Python script that renames all files in a folder by their date'],
  ['Debug an error', 'Explain this error and how to fix it: TypeError: Cannot read properties of undefined'],
  ['Explain code', 'Explain what a closure is in JavaScript, with a simple example'],
  ['Build something', 'Build a to-do list web app with HTML, CSS and JavaScript in one file'],
  ['Add a test', 'Write a unit test for a simple function that adds two numbers'],
  ['Review sample code', 'Review this sample for likely bugs without rewriting it: function add(a, b) { return a - b; }'],
  ['Write SQL', 'Write a SQL query that lists products priced above 20 from a products table'],
  ['Improve performance', 'Suggest one safe performance improvement for a function that searches a list'],
  ['Convert code', 'Convert this Python function to JavaScript: def square(n): return n * n'],
  ['PowerShell help', 'Write a PowerShell command to find the 10 largest files in a folder'],
  ['Validate a form', 'Show accessible client-side validation for a simple email input form'],
  ['Explain an API', 'Show a safe Python example of calling a public JSON API and handling errors'],
  ['Refactor safely', 'Refactor this sample function for readability without changing its behavior: def total(items): return sum(items)']
];

const BUILD_SUGGESTIONS = [
  ['Build a demo portfolio', 'Build a responsive demo portfolio website with fictional project cards and no personal contact details'],
  ['Make a task tracker', 'Build a simple task tracker with due dates and local storage'],
  ['Create a demo budget planner', 'Build a monthly budget planner using fictional sample expenses by category'],
  ['Build a recipe app', 'Create a recipe app with search and saved favorites'],
  ['Make a study planner', 'Build a study planner with fictional subjects, goals, and a sample weekly schedule'],
  ['Create a small shop', 'Build a simple online shop page with product cards and a shopping cart'],
  ['Build a notes app', 'Create a notes app seeded with fictional sample notes and browser-based saving'],
  ['Make a website', 'Build a clean landing page for a fictional neighborhood bookshop']
];

function chooseSuggestions(pool, previous = []) {
  const count = Math.min(4, pool.length);
  const key = item => JSON.stringify(Array.isArray(item) ? item[1] : item);
  const previousSet = new Set(previous.map(key));
  const fresh = pool.filter(item => !previousSet.has(key(item)));
  const candidates = fresh.length >= count ? fresh : pool;
  let selected = [];
  for (let attempt = 0; attempt < 8; attempt++) {
    const shuffled = [...candidates];
    for (let i = shuffled.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [shuffled[i], shuffled[j]] = [shuffled[j], shuffled[i]];
    }
    selected = shuffled.slice(0, count);
    if (selected.map(key).sort().join() !== [...previousSet].sort().join()) return selected;
  }
  return selected;
}

let cfg = { clientId: '', allowGuest: true, models: [], plan: 'free', upgradeUrl: '', upgradeNote: '', price: '', period: 'month', priceYear: '', upgradeUrlYear: '', paddle: null }, user = null, gsiLoaded = false, gsiInit = false;
let store = { chats: [], activeId: null }, busy = false, ctrl = null;

/* ---------- markdown (safe: everything is escaped first) ---------- */
function inline(s) {
  const codes = [];
  s = s.replace(/`([^`\n]+)`/g, (m, c) => { codes.push(c); return '\u0001' + (codes.length - 1) + '\u0001'; });
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/(^|[^*\w])\*([^*\s][^*]*?)\*(?!\*)/g, '$1<em>$2</em>');
  return s.replace(/\u0001(\d+)\u0001/g, (m, i) => '<code>' + codes[+i] + '</code>');
}
const KW = new Set(('abstract and as assert async await break case catch class const continue def default defer del delete do elif else enum except export extends final finally fn for from func function global go if impl implements import in instanceof interface is lambda let loop match mod mut namespace new nil not null of or package pass private protected pub public raise readonly return select self static struct super switch this throw trait try type typeof union unsafe use using var void volatile when where while with yield ' +
  'true false none True False None int float double bool boolean char long short byte str ' +
  'insert into values update set join left right inner outer on group by order having limit create table alter drop index primary key foreign references distinct all like between exists then end begin').split(' '));
const HASH_LANGS = new Set(['python', 'py', 'bash', 'sh', 'shell', 'zsh', 'yaml', 'yml', 'ruby', 'rb', 'powershell', 'ps1', 'toml', 'r', 'perl', 'makefile', 'dockerfile', 'ini', 'conf']);
const TOK_SLASH = /(\/\/[^\n]*|\/\*[\s\S]*?(?:\*\/|$))|("(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|`(?:\\.|[^`\\])*`?)|(\b\d[\d_]*(?:\.\d+)?\b)|([A-Za-z_$][\w$]*)/;
const TOK_HASH = /(#[^\n]*)|(\x22\x22\x22[\s\S]*?(?:\x22\x22\x22|$)|'''[\s\S]*?(?:'''|$)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|`(?:\\.|[^`\\])*`?)|(\b\d[\d_]*(?:\.\d+)?\b)|([A-Za-z_$][\w$]*)/;
const TOK_DASH = /(--[^\n]*|\/\*[\s\S]*?(?:\*\/|$))|("(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?|`(?:\\.|[^`\\])*`?)|(\b\d[\d_]*(?:\.\d+)?\b)|([A-Za-z_$][\w$]*)/;
/* Tiny syntax highlighter: every piece is escaped, so model output can never inject HTML. */
function highlight(code, lang) {
  if (code.length > 60000) return esc(code);
  lang = (lang || '').toLowerCase();
  const sql = lang === 'sql';
  const re = new RegExp((HASH_LANGS.has(lang) ? TOK_HASH : sql ? TOK_DASH : TOK_SLASH).source, 'g');
  let out = '', last = 0, m;
  while ((m = re.exec(code)) !== null) {
    out += esc(code.slice(last, m.index));
    const t = m[0];
    let cls = '';
    if (m[1] !== undefined) cls = 'tc';
    else if (m[2] !== undefined) cls = 'ts';
    else if (m[3] !== undefined) cls = 'tn';
    else if (KW.has(sql ? t.toLowerCase() : t)) cls = 'tk';
    else if (/^[ \t]*\(/.test(code.slice(re.lastIndex, re.lastIndex + 8))) cls = 'tf';
    out += cls ? '<span class="' + cls + '">' + esc(t) + '</span>' : esc(t);
    last = re.lastIndex;
  }
  return out + esc(code.slice(last));
}
/* ---------- files: downloads + svg previews ---------- */
const FILE_EXT = { python: 'py', py: 'py', javascript: 'js', js: 'js', typescript: 'ts', ts: 'ts', html: 'html', css: 'css', json: 'json', svg: 'svg', sql: 'sql', bash: 'sh', sh: 'sh', powershell: 'ps1', ps1: 'ps1', markdown: 'md', md: 'md', php: 'php', java: 'java', csv: 'csv', yaml: 'yml', yml: 'yml', xml: 'xml', text: 'txt', txt: 'txt' };
function codeBlock(b) {
  const lang = (b.lang || 'code').toLowerCase();
  const name = (b.name || '').replace(/[^\w.\-]/g, '').slice(0, 80) || ('dost-code.' + (FILE_EXT[lang] || 'txt'));
  let preview = '';
  if (lang === 'svg') {
    try { preview = '<div class="svgprev"><img alt="Image preview" src="data:image/svg+xml;base64,' + btoa(unescape(encodeURIComponent(b.code))) + '"></div>'; } catch (e) {}
  }
  return preview + '<div class="code" data-name="' + esc(name) + '"><div class="code-head"><span>' + esc(b.name || b.lang || 'code') +
    '</span><span class="cbtns"><button type="button" class="copy">Copy</button><button type="button" class="dl">Download</button></span></div><pre><code>' +
    highlight(b.code, lang) + '</code></pre></div>';
}
function renderMarkdown(src) {
  src = src.replace(/<think>[\s\S]*?(<\/think>|$)/g, '');  // hide any visible "thinking" text
  const blocks = [];
  src = src.replace(/```/g, '\n```');
  src = src.replace(/```([\w+#.-]*)(?:[ \t]+([\w.\-]+))?[ \t]*\n?([\s\S]*?)(```|$)/g, (m, lang, name, code) => {
    blocks.push({ lang, name: name || '', code: code.replace(/\n+$/, '') });
    return '\n\u0000' + (blocks.length - 1) + '\u0000\n';
  });
  const lines = esc(src).split('\n');
  let html = '', list = null, para = [];
  const flush = () => { if (para.length) { html += '<p>' + inline(para.join('<br>')) + '</p>'; para = []; } };
  const closeList = () => { if (list) { html += '</' + list + '>'; list = null; } };
  for (const line of lines) {
    let m;
    if ((m = line.match(/^\u0000(\d+)\u0000$/))) { flush(); closeList(); html += codeBlock(blocks[+m[1]]); continue; }
    if ((m = line.match(/^\s{0,3}(#{1,4})\s+(.+)$/))) { flush(); closeList(); const n = m[1].length + 1; html += '<h' + n + '>' + inline(m[2]) + '</h' + n + '>'; continue; }
    if (/^\s*(-{3,}|\*{3,})\s*$/.test(line)) { flush(); closeList(); html += '<hr>'; continue; }
    if ((m = line.match(/^\s*[-*\u2022]\s+(.+)$/))) { flush(); if (list !== 'ul') { closeList(); html += '<ul>'; list = 'ul'; } html += '<li>' + inline(m[1]) + '</li>'; continue; }
    if ((m = line.match(/^\s*\d+[.)]\s+(.+)$/))) { flush(); if (list !== 'ol') { closeList(); html += '<ol>'; list = 'ol'; } html += '<li>' + inline(m[1]) + '</li>'; continue; }
    if (!line.trim()) { flush(); closeList(); continue; }
    closeList(); para.push(line);
  }
  flush(); closeList();
  return html;
}

/* ---------- login ---------- */
function gsiReady() { gsiLoaded = true; tryInitGoogle(); }
function tryInitGoogle() {
  if (!gsiLoaded || !cfg.clientId || gsiInit || !window.google) return;
  gsiInit = true;
  google.accounts.id.initialize({ client_id: cfg.clientId, callback: onCredential, auto_select: false });
  google.accounts.id.renderButton($('#gbtn'), { type: 'standard', theme: 'outline', size: 'large', shape: 'pill', text: 'continue_with', logo_alignment: 'left', width: Math.max(200, Math.min(300, window.innerWidth - 100)) });
}
function showLogin(msg) {
  $('#app').hidden = true; $('#login').hidden = false;
  const hasG = !!cfg.clientId, hasGuest = cfg.allowGuest !== false;
  $('#googleBox').hidden = !hasG; $('#guestBox').hidden = !hasGuest; $('#orRow').hidden = !(hasG && hasGuest);
  if (!hasG && !hasGuest && !msg) msg = 'Sign-in is not set up on this server yet.';
  const err = $('#loginErr'); err.hidden = !msg; err.textContent = msg || '';
  tryInitGoogle();
  if (cfg.clientId) setTimeout(() => { if (!gsiLoaded && !$('#login').hidden) { err.hidden = false; err.textContent = 'Could not load Google sign-in. Check your internet connection and refresh.'; } }, 5000);
}
async function onCredential(resp) {
  try {
    const r = await fetch('/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ credential: resp.credential }) });
    const d = await r.json();
    if (!r.ok) return showLogin(d.error || 'Sign-in failed.');
    user = d.user; showApp();
  } catch (e) { showLogin('Could not reach the server.'); }
}
$('#guestBtn').addEventListener('click', async () => {
  try {
    const r = await fetch('/api/guest', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: $('#guestName').value.trim() }) });
    const d = await r.json();
    if (r.ok) { user = d.user; showApp(); } else showLogin(d.error || 'Could not sign in.');
  } catch (e) { showLogin('Could not reach the server.'); }
});
$('#guestName').addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); $('#guestBtn').click(); } });
$('#signout').addEventListener('click', async () => {
  if (busy && ctrl) ctrl.abort();
  try { await fetch('/api/logout', { method: 'POST' }); } catch (e) {}
  if (window.google && cfg.clientId) google.accounts.id.disableAutoSelect();
  user = null; showLogin();
});

/* ---------- chat store (per user, in this browser) ---------- */
const storeKey = () => 'dost:v2:' + (user ? user.sub : 'x');
function save() {
  /* big attached files can be larger than the browser's storage: keep everything in memory, and if saving
     fails, save a copy where only the big files are shortened (they stay complete until you reload). */
  const key = storeKey();
  const cut = n => function (k, v) {
    if (n != null && this.kind === 'image' && (k === 'data' || k === 'url')) return undefined;
    return (n != null && k === 'text' && (this.kind === 'file' || this.kind === 'paste') && typeof v === 'string' && v.length > n)
      ? v.slice(0, n) + '\n[...shortened to save space in this browser...]' : v;
  };
  for (const n of [null, 30000, 4000, 0]) { try { localStorage.setItem(key, JSON.stringify(store, cut(n))); return; } catch (e) {} }
}
function loadStore() {
  store = { chats: [], activeId: null };
  try { const s = JSON.parse(localStorage.getItem(storeKey())); if (s && Array.isArray(s.chats)) store = s; } catch (e) {}
  if (!store.chats.length) newChat();
  if (!store.chats.some(c => c.id === store.activeId)) store.activeId = store.chats[0].id;
}
const activeChat = () => store.chats.find(c => c.id === store.activeId);
function newChat() {
  const cur = store.chats.find(c => c.id === store.activeId);
  if (cur && !cur.messages.length) return;
  const c = { id: Date.now().toString(36) + Math.random().toString(36).slice(2, 6), title: 'New chat', mode: (cur && cur.mode) || 'chat', model: (cur && cur.model) || 'auto', messages: [], updated: Date.now() };
  store.chats.unshift(c); store.activeId = c.id;
}
function deleteChat(id) {
  store.chats = store.chats.filter(c => c.id !== id);
  if (!store.chats.length) { store.activeId = null; newChat(); }
  if (!store.chats.some(c => c.id === store.activeId)) store.activeId = store.chats[0].id;
  save(); renderAll();
}

/* ---------- rendering ---------- */
function setAvatar(node, u) {
  node.innerHTML = '';
  if (u.picture) { const img = document.createElement('img'); img.className = 'ava'; img.referrerPolicy = 'no-referrer'; img.alt = ''; img.src = u.picture; img.onerror = () => { node.textContent = (u.name || '?')[0].toUpperCase(); }; node.appendChild(img); node.style.background = 'none'; }
  else { node.textContent = (u.name || '?')[0].toUpperCase(); }
}
function showApp() {
  $('#login').hidden = true; $('#app').hidden = false;
  setAvatar($('#uava'), user);
  $('#uname').textContent = user.name || 'User';
  $('#umail').textContent = user.email || 'Guest mode';
  loadStore(); buildModelSelect(); renderPlanUI(); renderAll(); $('#input').focus();
  fetch('/api/me').then(r => r.json()).then(d => { applyMe(d); buildModelSelect(); renderPlanUI(); }).catch(() => {});
}
function renderAll() { renderSidebar(); renderMessages(); }
let sideFilter = 'all', recOpen = true, showAllChats = false;
const ICON_MORE = '<svg width="18" height="18" viewBox="0 0 24 24" fill="currentColor"><circle cx="5" cy="12" r="1.8"/><circle cx="12" cy="12" r="1.8"/><circle cx="19" cy="12" r="1.8"/></svg>';
function closePops() { $('#ctx').hidden = true; $('#userMenu').hidden = true; document.querySelectorAll('.more.open').forEach(b => b.classList.remove('open')); }
function renameChat(c) {
  const t = prompt('Rename chat', c.title); if (t == null) return;
  const v = t.trim().slice(0, 80); if (!v) return; c.title = v; save(); renderAll();
}
function openChatMenu(btn, c) {
  const m = $('#ctx'); m.innerHTML = '';
  const r1 = el('button', 'pop-row', 'Rename'); r1.type = 'button'; r1.addEventListener('click', () => { closePops(); renameChat(c); });
  const r2 = el('button', 'pop-row dng', 'Delete'); r2.type = 'button'; r2.addEventListener('click', () => { closePops(); if (!busy) deleteChat(c.id); });
  m.append(r1, r2); m.hidden = false; btn.classList.add('open');
  const b = btn.getBoundingClientRect(), w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(innerWidth - w - 8, b.right - w)) + 'px';
  m.style.top = (b.bottom + h + 8 > innerHeight ? Math.max(8, b.top - h - 4) : b.bottom + 4) + 'px';
}
function renderSidebar() {
  const list = $('#list'); list.innerHTML = '';
  const q = ($('#search').value || '').trim().toLowerCase();
  const rows = [...store.chats].sort((a, b) => b.updated - a.updated).filter(c =>
    (sideFilter === 'all' || (sideFilter === 'code') === (c.mode === 'code')) &&
    (!q || c.title.toLowerCase().includes(q) || c.messages.some(m => m.content.toLowerCase().includes(q))));
  if (!rows.length) list.appendChild(el('div', 'nochats', q ? 'No chats match your search.' : 'No chats here yet.'));
  const visibleRows = showAllChats || q ? rows : rows.slice(0, 4);
  visibleRows.forEach(c => {
    const it = el('div', 'item' + (c.id === store.activeId ? ' active' : ''));
    const dot = el('span', 'chat-dot'); dot.setAttribute('aria-hidden', 'true'); it.appendChild(dot);
    it.appendChild(el('span', '', c.title));
    if (c.mode === 'code' || c.mode === 'self') it.appendChild(el('em', 'tag', c.mode === 'self' ? 'build' : 'code'));
    const more = el('button', 'more'); more.type = 'button'; more.title = 'Chat options'; more.setAttribute('aria-label', 'Chat options'); more.innerHTML = ICON_MORE;
    more.addEventListener('click', e => { e.stopPropagation(); const open = more.classList.contains('open'); closePops(); if (!open) openChatMenu(more, c); });
    it.appendChild(more);
    it.addEventListener('click', () => { if (busy) return; closePops(); store.activeId = c.id; save(); renderAll(); document.body.classList.remove('sb-open'); });
    list.appendChild(it);
  });
  const t = { all: 'Chats', chat: 'Chats \u00b7 Chat', code: 'Chats \u00b7 Code' }[sideFilter]; $('#recTxt').textContent = t;
  list.hidden = !recOpen;
  const viewAll = $('#viewAll');
  viewAll.hidden = !recOpen || !!q || rows.length <= 4;
  viewAll.textContent = showAllChats ? 'Show less' : 'View all';
}
function makeRow(role, content, att) {
  const row = el('div', 'row ' + (role === 'user' ? 'user' : 'bot'));
  const bubble = el('div', 'bubble');
  if (role === 'user') bubble.textContent = content;
  else {
    const avatar = el('div', 'bot-ava'), icon = el('img');
    icon.src = '/dost-ai-icon.png'; icon.alt = '';
    avatar.appendChild(icon); row.appendChild(avatar);
    bubble.classList.add('md'); bubble.innerHTML = renderMarkdown(content);
  }
  if (role === 'user' && att && att.length) {
    const w = el('div', 'uwrap'), cs = el('div', 'achips');
    att.forEach(a => cs.appendChild(chipEl(a)));
    w.appendChild(cs); if (content) w.appendChild(bubble); row.appendChild(w);
  } else row.appendChild(bubble);
  row._bubble = bubble; return row;
}
const PILL_ICONS = {
  'Write': '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z"/></svg>',
  'Learn': '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M22 10L12 5 2 10l10 5 10-5z"/><path d="M6 12v5c3 2.5 9 2.5 12 0v-5"/></svg>',
  'Code': '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M16 18l6-6-6-6M8 6l-6 6 6 6"/></svg>',
  'Life stuff': '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M17 8h1a4 4 0 010 8h-1M3 8h14v8a4 4 0 01-4 4H7a4 4 0 01-4-4zM7 2v2M11 2v2M15 2v2"/></svg>',
  "Dost's choice": '<svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18h6M10 22h4M12 2a7 7 0 00-4 12.7c.6.5 1 1.2 1 2V17h6v-.3c0-.8.4-1.5 1-2A7 7 0 0012 2z"/></svg>'
};
const PILLS = [
  ['Write', ['Draft a polite, general email asking for a deadline extension without including personal reasons', 'Turn these sample notes into a clear message: team meeting moved to Friday; bring project updates', 'Write a short, funny story about a lost umbrella', "Rewrite this sample sentence professionally: 'send me the report now'"]],
  ['Learn', ['Explain how the internet works like I am 12', 'Explain compound interest with a simple example', 'Mujhe study karne ke 5 asaan tips batao', 'Ask me 5 interview questions for a junior developer']],
  ['Code', ['Write a Python script that renames all files in a folder by their date', 'Explain what a closure is in JavaScript, with a simple example', 'Build a to-do list web app with HTML, CSS and JavaScript in one file', 'Review this sample for likely bugs without rewriting it: function add(a, b) { return a - b; }']],
  ['Life stuff', ['Create a sample daily plan with 3 priorities for a typical weekday', 'Suggest 3 affordable vegetarian dinners', 'Plan a sample one-day city trip with a museum, a garden, and local food', 'Compare taking the train and bus for a weekend trip by cost, comfort, and travel time']],
  ["Dost's choice", null]
];
function greetWord() { const h = new Date().getHours(); return h < 5 ? 'Night' : h < 12 ? 'Morning' : h < 17 ? 'Afternoon' : h < 22 ? 'Evening' : 'Night'; }
function useIdea(text) {
  input.value = text; grow(); updateSend(); input.focus();
  const a = text.indexOf('['), b = text.indexOf(']', a);
  try { if (a >= 0 && b > a) input.setSelectionRange(a, b + 1); else input.setSelectionRange(text.length, text.length); } catch (e) {}
}
function ideaRows(panel, list) {
  panel.innerHTML = '';
  list.slice(0, 4).forEach(t => { const r = el('button', 'prow', t); r.type = 'button'; r.addEventListener('click', () => { if (!busy) useIdea(t); }); panel.appendChild(r); });
  panel.hidden = false;
}
function emptyState() {
  const box = el('div', 'empty');
  const logo = el('div', 'logo'), icon = el('img');
  icon.src = '/dost-ai-icon.png'; icon.alt = '';
  logo.appendChild(icon); box.appendChild(logo);
  const mode = activeChat().mode, self = mode === 'self', code = mode === 'code' || self;
  if (!code || self) {
    if (self) {
      box.appendChild(el('h2', '', 'What are we building?'));
      box.appendChild(el('p', '', 'Describe a project or idea. Dost can help you plan it, build it and improve it.'));
    } else {
      box.appendChild(el('h2', '', greetWord() + ', ' + ((user.name || 'there').split(' ')[0])));
    }
    const pills = el('div', 'pills'), panel = el('div', 'plist'); panel.hidden = true;
    const codeIdeas = chooseSuggestions(self ? BUILD_SUGGESTIONS : CODE_SUGGESTIONS).map(x => x[1]);
    const all = [...SUGGESTIONS.map(x => x[1]), ...codeIdeas];
    const chat = activeChat();
    let savedStarter = chat.starter && chat.starter.mode === mode ? chat.starter : null;
    let lastChoice = savedStarter && Array.isArray(savedStarter.choices) ? savedStarter.choices : [];
    let open = null;
    const buttons = new Map();
    const showCategory = (name, b, ideas, restoring) => {
      const choice = !ideas;
      if (open === name && !choice && !restoring) {
        open = null; panel.hidden = true; b.classList.remove('on');
        chat.starter = { mode, category: null, choices: lastChoice }; save();
        return;
      }
      open = name; pills.querySelectorAll('.pill').forEach(x => x.classList.toggle('on', x === b));
      const selected = ideas || chooseSuggestions(all.map(t => [t, t]), lastChoice).map(x => x[1]);
      if (choice) lastChoice = selected;
      chat.starter = { mode, category: name, choices: lastChoice };
      savedStarter = chat.starter; save();
      ideaRows(panel, selected);
    };
    PILLS.forEach(([name, list]) => {
      const b = el('button', 'pill'); b.type = 'button'; b.innerHTML = PILL_ICONS[name]; b.appendChild(el('span', '', name));
      buttons.set(name, b);
      b.addEventListener('click', () => showCategory(name, b, name === 'Code' ? codeIdeas : list, false));
      pills.appendChild(b);
    });
    if (savedStarter && savedStarter.category) {
      const savedPill = PILLS.find(([name]) => name === savedStarter.category);
      if (savedPill) {
        const [name, list] = savedPill;
        showCategory(name, buttons.get(name), name === 'Code' ? codeIdeas : list, true);
      }
    }
    box.append(pills, panel);
    return box;
  }
  box.appendChild(el('h2', '', 'What are we building?'));
  box.appendChild(el('p', '', 'Paste code or an error, or describe what you need. Dost writes, fixes and explains code.'));
  const pool = CODE_SUGGESTIONS;
  const panel = el('div', 'plist'); let shown = [];
  const more = el('button', 'suggestion-refresh'); more.type = 'button'; more.setAttribute('aria-label', 'Show different suggestions');
  more.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M20 7v5h-5M4 17v-5h5"/><path d="M5.6 9a7 7 0 0 1 11.6-2L20 12M4 12l2.8 5a7 7 0 0 0 11.6-2"/></svg>More ideas';
  const draw = () => { shown = chooseSuggestions(pool, shown); ideaRows(panel, shown.map(x => x[1])); };
  more.addEventListener('click', draw);
  draw(); const tools = el('div', 'suggestion-tools'); tools.appendChild(more);
  box.append(panel, tools);
  return box;
}
function renderMessages() {
  const box = $('#messages'); box.innerHTML = '';
  const chat = activeChat();
  applyMode();
  $('#ttl').textContent = chat.title === 'New chat' ? 'Dost' : chat.title;
  if (!chat.messages.length) { box.appendChild(emptyState()); return; }
  const inner = el('div', 'inner'); box.appendChild(inner);
  chat.messages.forEach(m => inner.appendChild(makeRow(m.role, m.content, m.att)));
  box.scrollTop = box.scrollHeight;
}
function scrollDown(force) {
  const b = $('#messages');
  if (force || b.scrollHeight - b.scrollTop - b.clientHeight < 160) b.scrollTop = b.scrollHeight;
}

/* ---------- sending ---------- */
const input = $('#input'), sendBtn = $('#send'), form = $('#form');
function updateSend() { sendBtn.disabled = !busy && !input.value.trim() && !atts.length; }
function setBusy(v) { busy = v; sendBtn.innerHTML = v ? ICON_STOP : ICON_SEND; $('#modeChat').disabled = $('#modeCode').disabled = $('#modeSelf').disabled = $('#modelSel').disabled = v; updateSend(); }
function applyMe(d) {
  cfg.models = d.models || []; cfg.plan = d.plan || 'free';
  cfg.upgradeUrl = d.upgradeUrl || ''; cfg.upgradeNote = d.upgradeNote || ''; cfg.price = d.price || ''; cfg.period = d.period || 'month'; cfg.priceYear = d.priceYear || ''; cfg.upgradeUrlYear = d.upgradeUrlYear || ''; cfg.paddle = d.paddle || null;
}
function renderPlanUI() {
  $('#uplan').textContent = cfg.plan === 'owner' ? 'Owner' : cfg.plan === 'premium' ? 'Premium' : (user && user.email ? 'Free' : 'Guest');
  const showUpgrade = cfg.plan === 'free' && cfg.models.some(m => m.locked);
  $('#upgradeBtn').hidden = !showUpgrade; $('#unlock').hidden = !showUpgrade; $('#pickRow').hidden = !showUpgrade;
  $('#adminBtn').hidden = cfg.plan !== 'owner';
  $('#modeSelf').hidden = cfg.plan !== 'owner';
}
function openDlg(title, build, wide) {
  const dlg = $('#dlg'); dlg.innerHTML = ''; dlg.className = wide ? 'wide' : '';
  const head = el('div', 'dlg-head'); head.appendChild(el('h3', '', title));
  const x = el('button', 'dlg-x', '×'); x.type = 'button'; x.setAttribute('aria-label', 'Close');
  x.addEventListener('click', () => dlg.close()); head.appendChild(x); dlg.appendChild(head);
  const body = el('div', 'dlg-body'); dlg.appendChild(body); build(body); dlg.showModal();
}
function openUpgrade() {
  openDlg('Choose your plan', body => {
    const mk = (cls, name, sub, price, feats, foot) => {
      const c = el('div', 'plan ' + cls); c.appendChild(el('h4', '', name)); c.appendChild(el('div', 'sub', sub));
      const pr = el('div', 'price', price); if (cfg.period && cls === 'pro' && price !== 'Free') pr.appendChild(el('small', '', ' / ' + cfg.period)); c.appendChild(pr);
      const ul = el('ul'); feats.forEach(f => ul.appendChild(el('li', '', f))); c.appendChild(ul); c.appendChild(foot); return c;
    };
    const locked = cfg.models.filter(m => m.locked || m.premium).map(m => m.label);
    const grid = el('div', 'plans');
    const here = el('div', 'cur', cfg.plan === 'free' ? 'Your current plan' : 'Included');
    grid.appendChild(mk('', 'Free', 'Everything you need to get started', 'Free',
      ['Dost Auto and the free open models', 'Chat mode and Code mode', 'Chats saved in your browser', 'Fair daily limit'], here));
    let foot;
    if (cfg.plan === 'owner') foot = el('div', 'cur', 'You are the owner: everything is free');
    else if (cfg.plan === 'premium') foot = el('div', 'cur', 'Your current plan');
    else if (!user || !user.email) foot = el('div', 'dlg-warn dlg-small', 'Premium is tied to your Google account. Sign out and continue with Google first.');
    else if (cfg.upgradeUrl || cfg.paddle) { foot = el('button', 'primary dlg-btn', 'Get Premium'); foot.type = 'button'; foot.style.margin = '0'; foot.addEventListener('click', openCheckout); }
    else foot = el('div', 'cur', 'Ask the owner to unlock it');
    const pro = mk('pro', 'Premium', 'The strongest models from every provider', cfg.price || 'Premium',
      ['Everything in Free', 'Claude models' + (locked.length ? ' (' + locked.length + ')' : ''), 'Best models for hard coding and reasoning', 'Switch models any time in the picker'], foot);
    pro.insertBefore(el('span', 'badge', 'Best value'), pro.firstChild); grid.appendChild(pro); body.appendChild(grid);
    if (locked.length) body.appendChild(el('p', 'dlg-small', 'Includes: ' + locked.join(', ') + '.'));
    if (cfg.upgradeNote) body.appendChild(el('p', 'dlg-small', cfg.upgradeNote));
    if (user && user.email && cfg.plan === 'free') body.appendChild(el('p', 'dlg-small', 'After you pay, the owner switches Premium on for ' + user.email + '. Pay with this same email.'));
  }, true);
}
function toast(msg) {
  let t = $('#toast'); if (!t) { t = el('div', 'toast'); t.id = 'toast'; document.body.appendChild(t); }
  t.textContent = msg; t.classList.add('show'); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove('show'), 6000);
}
let paddleReady = null;
function loadPaddle() {
  if (paddleReady) return paddleReady;
  paddleReady = new Promise((ok, no) => {
    const sc = document.createElement('script'); sc.src = 'https://cdn.paddle.com/paddle/v2/paddle.js';
    sc.onload = () => {
      try {
        if (cfg.paddle.env === 'sandbox') window.Paddle.Environment.set('sandbox');
        window.Paddle.Initialize({ token: cfg.paddle.token, eventCallback: ev => { if (ev && ev.name === 'checkout.completed') waitForPremium(); } });
        ok(window.Paddle);
      } catch (e) { no(e); }
    };
    sc.onerror = () => no(new Error('load'));
    document.head.appendChild(sc);
  });
  paddleReady.catch(() => { paddleReady = null; });
  return paddleReady;
}
async function payWithPaddle(priceId, btn, box) {
  const note = box.querySelector('.pnote') || box.appendChild(el('p', 'dlg-small pnote'));
  btn.disabled = true; note.textContent = 'Opening secure checkout...';
  try {
    const P = await loadPaddle();
    P.Checkout.open({ items: [{ priceId, quantity: 1 }], customer: { email: user.email }, customData: { dost_email: user.email } });
    note.textContent = '';
  } catch (e) { note.textContent = 'Could not open the payment window. Check your connection or ad blocker and try again.'; }
  btn.disabled = false;
}
async function waitForPremium() {
  const dlg = $('#dlg'); if (dlg.open) dlg.close();
  toast('Payment received. Turning Premium on...');
  for (let i = 0; i < 30; i++) {
    await new Promise(r => setTimeout(r, 2000));
    try { const d = await (await fetch('/api/me')).json(); if (d.plan !== 'free') { applyMe(d); buildModelSelect(); renderPlanUI(); toast('Premium is on. Enjoy!'); return; } } catch (e) {}
  }
  toast('Payment received. Premium can take a minute: refresh the page shortly.');
}
function openCheckout() {
  openDlg('Configure your plan', body => {
    const P = cfg.paddle;
    const opts = [{ id: 'm', name: 'Premium monthly', sub: 'All premium models, billed every ' + (cfg.period || 'month'), price: cfg.price, per: '/' + (cfg.period || 'month'), url: cfg.upgradeUrl, priceId: P && P.month }];
    if (P ? (P.year && cfg.priceYear) : (cfg.priceYear && cfg.upgradeUrlYear)) opts.push({ id: 'y', name: 'Premium yearly', sub: 'All premium models, billed once a year', price: cfg.priceYear, per: '/year', url: cfg.upgradeUrlYear, priceId: P && P.year });
    let cur = opts[0];
    const wrap = el('div', 'co'), left = el('div'), right = el('div', 'sum');
    const grid = el('div', 'opts'); if (opts.length === 1) grid.style.gridTemplateColumns = '1fr';
    const draw = () => {
      grid.innerHTML = '';
      opts.forEach(o => {
        const b = el('button', 'opt' + (o === cur ? ' sel' : '')); b.type = 'button'; b.appendChild(el('i'));
        const t = el('div'); t.appendChild(el('b', '', o.name)); t.appendChild(el('span', '', o.sub)); t.appendChild(el('em', '', o.price + ' ' + o.per)); b.appendChild(t);
        b.addEventListener('click', () => { cur = o; draw(); sum(); }); grid.appendChild(b);
      });
    };
    left.appendChild(grid);
    left.appendChild(el('h5', '', 'Account'));
    left.appendChild(el('div', 'secure', 'Premium will be switched on for your Google account: ' + user.email));
    left.appendChild(el('h5', '', 'Payment method'));
    left.appendChild(el('div', 'secure', cfg.paddle ? 'Your card and billing details are entered in a secure Paddle window after you press Subscribe. Paddle handles the payment and tax, and Dost never sees or stores your card number. Premium turns on automatically.' : 'You enter your card and billing details on our payment partner\u2019s secure page after you press Subscribe. Dost never sees or stores your card number. Please pay with the same email as above.'));
    const chk = document.createElement('input'); chk.type = 'checkbox';
    const sb = el('button', 'primary', 'Subscribe'); sb.type = 'button'; sb.disabled = true;
    const sumBox = el('div');
    function sum() {
      sumBox.innerHTML = '';
      [['Premium', cur.price], ['Subtotal', cur.price], ['Tax', 'calculated at payment']].forEach(r => { const d = el('div', 'row'); d.append(el('span', '', r[0]), el('span', '', r[1])); sumBox.appendChild(d); });
      const t = el('div', 'row tot'); t.append(el('span', '', 'Total due today'), el('span', '', cur.price)); sumBox.appendChild(t);
    }
    right.appendChild(el('h4', '', 'Premium plan')); right.appendChild(sumBox);
    const lab = document.createElement('label'); lab.append(chk, el('span', '', (cfg.paddle ? 'I agree to pay and to have Premium turned on for ' + user.email + '. Paddle is the seller of record and sends the receipt.' : 'I understand Premium is turned on for ' + user.email + ' by the site owner after my payment is received.')));
    right.append(lab, sb);
    chk.addEventListener('change', () => { sb.disabled = !chk.checked; });
    sb.addEventListener('click', () => {
      if (!chk.checked) return;
      if (cfg.paddle) return payWithPaddle(cur.priceId, sb, right);
      window.open(cur.url, '_blank', 'noopener,noreferrer');
    });
    draw(); sum(); wrap.append(left, right); body.appendChild(wrap);
  }, true);
}
function openAdmin() {
  openDlg('Premium users', body => {
    const form = el('div', 'adm-form');
    const email = document.createElement('input'); email.type = 'email'; email.placeholder = 'customer@gmail.com'; email.autocomplete = 'off';
    const days = document.createElement('select');
    [['30', '30 days'], ['90', '90 days'], ['365', '1 year'], ['0', 'Forever']].forEach(([v, t]) => { const o = document.createElement('option'); o.value = v; o.textContent = t; days.appendChild(o); });
    const add = el('button', 'primary', 'Grant'); add.type = 'button';
    form.append(email, days, add); body.appendChild(form);
    const msg = el('div', 'dlg-small'); body.appendChild(msg);
    const list = el('div', 'adm-list'); body.appendChild(list);
    function draw(users) {
      list.innerHTML = '';
      if (!users.length) { list.appendChild(el('p', 'dlg-small', 'No Premium users yet.')); return; }
      users.forEach(u => {
        const row = el('div', 'adm-row'), info = el('div', 'adm-info');
        info.appendChild(el('b', '', u.email));
        info.appendChild(el('span', '', u.until ? 'until ' + new Date(u.until * 1000).toLocaleDateString() + (u.expired ? ' (expired)' : '') : 'forever'));
        const rm = el('button', 'adm-x', 'Remove'); rm.type = 'button';
        rm.addEventListener('click', () => call({ action: 'revoke', email: u.email }));
        row.append(info, rm); list.appendChild(row);
      });
    }
    async function call(payload) {
      msg.textContent = '';
      try {
        const r = await fetch('/api/admin/premium', payload ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) } : undefined);
        const d = await r.json();
        if (!r.ok) { msg.textContent = d.error || 'Something went wrong.'; return; }
        draw(d.users);
        if (payload && payload.action === 'grant') { email.value = ''; msg.textContent = 'Premium granted.'; }
      } catch (e) { msg.textContent = 'Could not reach the server.'; }
    }
    add.addEventListener('click', () => call({ action: 'grant', email: email.value.trim(), days: +days.value }));
    call();
  });
}
function buildModelSelect() {
  const sel = $('#modelSel'); sel.innerHTML = '';
  const groups = {};
  (cfg.models.length ? cfg.models : [{ id: 'auto', label: 'Dost Auto', group: 'Free', available: true }]).forEach(m => {
    let g = groups[m.group];
    if (!g) { g = document.createElement('optgroup'); g.label = m.group; groups[m.group] = g; sel.appendChild(g); }
    const o = document.createElement('option');
    o.value = m.id; o.textContent = (m.locked ? '🔒 ' : '') + m.label + (m.note ? ' — ' + m.note : ''); o.disabled = !m.available;
    g.appendChild(o);
  });
  syncModel();
}
function syncModel() {
  const chat = activeChat(); if (!chat) return;
  const sel = $('#modelSel');
  let id = chat.model || 'auto';
  const opt = [...sel.options].find(o => o.value === id);
  if (!opt || opt.disabled) id = 'auto';
  sel.value = id;
}
function applyMode() {
  const chat = activeChat();
  if (chat.mode === 'self' && cfg.plan !== 'owner') chat.mode = 'code';
  const m = chat.mode || 'chat', code = m === 'code', self = m === 'self';
  document.body.classList.toggle('code-mode', code || self);
  $('#modeChat').classList.toggle('on', m === 'chat'); $('#modeCode').classList.toggle('on', code); $('#modeSelf').classList.toggle('on', self);
  $('#badge').textContent = self ? 'Build mode' : code ? 'Code mode' : 'Online';
  input.placeholder = self ? 'Describe a project to build or improve...' : code ? 'Describe what to build, or paste your code and error...' : 'How can I help you today?';
  syncModel();
  $('#foot').textContent = self ? 'Describe what you want to build. Test generated code before you rely on it.' : code ? 'Dost can make mistakes. Test code before you rely on it.' : 'Dost can make mistakes. Check important information.';
}
function setMode(m) {
  if (busy) return;
  const chat = activeChat(); if (chat.mode === m) return;
  chat.mode = m; save(); renderAll(); input.focus();
}
function grow() { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 190) + 'px'; }

async function send(text, atts0) {
  atts0 = atts0 || [];
  const label = text || (atts0[0] && atts0[0].name) || 'Attachment';
  const chat = activeChat();
  let inner = $('#messages .inner');
  if (!inner) { $('#messages').innerHTML = ''; inner = el('div', 'inner'); $('#messages').appendChild(inner); }
  chat.messages.push({ role: 'user', content: text, att: atts0 });
  if (chat.title === 'New chat') chat.title = label.length > 40 ? label.slice(0, 40) + '\u2026' : label;
  chat.updated = Date.now(); save(); renderSidebar(); $('#ttl').textContent = chat.title;
  const userRow = makeRow('user', text, atts0); inner.appendChild(userRow);
  const row = makeRow('assistant', ''); const bubble = row._bubble;
  bubble.innerHTML = '<span class="typing"><i></i><i></i><i></i></span>';
  inner.appendChild(row); scrollDown(true);
  setBusy(true); ctrl = new AbortController();
  let reply = '', failed = false, aborted = false;
  try {
    const res = await fetch('/chat', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ messages: chat.messages.slice(-40).map((m, i, arr) => ({ role: m.role, content: fullText(m), images: (i === arr.length - 1 && m.role === 'user') ? imagesOf(m) : [] })), mode: chat.mode || 'chat', model: $('#modelSel').value || 'auto' }), signal: ctrl.signal });
    if (res.status === 401) { chat.messages.pop(); save(); user = null; showLogin('Your session expired. Please sign in again.'); return; }
    const reader = res.body.getReader(), dec = new TextDecoder();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      reply += dec.decode(value, { stream: true });
      bubble.innerHTML = renderMarkdown(reply); scrollDown(false);
    }
  } catch (err) {
    if (err.name === 'AbortError') aborted = true;
    else { failed = true; reply = reply || '[Error: Could not reach the server. Is dost_web.py still running?]'; }
  } finally { setBusy(false); ctrl = null; }
  if (!user) return;
  if (!aborted && !failed && !reply.trim()) reply = '[Error: Dost sent back an empty reply. Look at the terminal window where dost_web.py is running for the error message, then try again.]';
  if (aborted && !reply.trim()) {
    chat.messages.pop(); userRow.remove(); row.remove(); input.value = text; atts.push(...atts0); renderTray(); grow(); updateSend();
  } else if (failed || reply.startsWith('[Error')) {
    bubble.classList.add('err'); bubble.innerHTML = renderMarkdown(reply);
    chat.messages.pop(); input.value = text; atts.push(...atts0); renderTray(); grow(); updateSend();
  } else {
    if (!reply.trim()) { reply = '[No reply received]'; bubble.innerHTML = renderMarkdown(reply); }
    chat.messages.push({ role: 'assistant', content: reply });
  }
  chat.updated = Date.now(); save(); renderSidebar(); input.focus();
}

form.addEventListener('submit', e => {
  e.preventDefault();
  if (busy) return;
  const text = input.value.trim();
  if (!text && !atts.length) return;
  const a = atts.splice(0); renderTray();
  input.value = ''; grow(); updateSend(); send(text, a);
});
sendBtn.addEventListener('click', e => { if (busy) { e.preventDefault(); if (ctrl) ctrl.abort(); } });
input.addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); if (!busy) form.requestSubmit(); } });
input.addEventListener('input', () => { grow(); updateSend(); });
$('#newChat').addEventListener('click', () => { if (busy) return; newChat(); save(); renderAll(); document.body.classList.remove('sb-open'); input.focus(); });
$('#modelSel').addEventListener('change', () => { if (busy) return; activeChat().model = $('#modelSel').value; save(); });
$('#unlock').addEventListener('click', openUpgrade);
$('#upgradeBtn').addEventListener('click', openUpgrade);
$('#adminBtn').addEventListener('click', () => { location.href = '/admin'; });
$('#dlg').addEventListener('click', e => { if (e.target === $('#dlg')) $('#dlg').close(); });
$('#modeChat').addEventListener('click', () => setMode('chat'));
$('#modeCode').addEventListener('click', () => setMode('code'));
$('#modeSelf').addEventListener('click', () => setMode('self'));
$('#menu').addEventListener('click', () => {
  if (innerWidth <= 820) document.body.classList.add('sb-open');
  else document.body.classList.remove('sidebar-collapsed');
});
$('#sbClose').addEventListener('click', () => {
  if (innerWidth <= 820) document.body.classList.remove('sb-open');
  else document.body.classList.add('sidebar-collapsed');
});
$('#search').addEventListener('input', () => renderSidebar());
$('#recBtn').addEventListener('click', () => { recOpen = !recOpen; $('#recBtn').setAttribute('aria-expanded', recOpen); renderSidebar(); });
$('#viewAll').addEventListener('click', () => { showAllChats = !showAllChats; renderSidebar(); });
$('#filterBtn').addEventListener('click', () => {
  sideFilter = { all: 'chat', chat: 'code', code: 'all' }[sideFilter];
  const f = $('#filterBtn'); f.classList.toggle('on', sideFilter !== 'all'); f.title = 'Show: ' + { all: 'all chats', chat: 'chat mode only', code: 'code mode only' }[sideFilter]; recOpen = true; $('#recBtn').setAttribute('aria-expanded', 'true'); renderSidebar();
});
$('#userBtn').addEventListener('click', e => { e.stopPropagation(); const m = $('#userMenu'), was = m.hidden; closePops(); m.hidden = !was; });
document.addEventListener('click', e => { if (!e.target.closest('.pop')) closePops(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') closePops(); });
$('#list').addEventListener('scroll', closePops);
$('#overlay').addEventListener('click', () => document.body.classList.remove('sb-open'));
$('#messages').addEventListener('click', e => {
  const dl = e.target.closest('.dl');
  if (dl) {
    const box = dl.closest('.code');
    const file = new Blob([box.querySelector('code').textContent], { type: 'text/plain;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(file);
    a.download = box.dataset.name || 'dost-code.txt';
    document.body.appendChild(a); a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
    return;
  }
  const b = e.target.closest('.copy'); if (!b) return;
  const code = b.closest('.code').querySelector('code').textContent;
  navigator.clipboard.writeText(code).then(() => { b.textContent = 'Copied'; setTimeout(() => { b.textContent = 'Copy'; }, 1500); });
});

/* ---------- attachments: pasted text + code files ---------- */
let atts = [];
const MAX_ATT_CHARS = 420000, MAX_ATTS = 12, MAX_FILE_BYTES = 2000000;
const ICON_EDIT = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z"/></svg>';
const fullText = m => {
  let t = m.content || ((m.att && m.att.length) ? 'See the attached content below.' : '');
  (m.att || []).forEach(a => { if (a.kind === 'image') return; t += '\n\n--- ' + (a.kind === 'paste' ? 'Pasted text' : 'File: ' + a.name) + ' ---\n' + a.text + '\n--- end ---'; });
  return t;
};
const fmtSize = n => n < 1000 ? n + ' B' : n < 1e6 ? (n < 1e4 ? (n / 1000).toFixed(1) : Math.round(n / 1000)) + ' kB' : (n / 1e6).toFixed(1) + ' MB';
function chipEl(a, onEdit, onDel) {
  if (a.kind === 'image') return imgChip(a, onDel);
  const isFile = a.kind === 'file';
  const c = el('div', 'achip ' + (isFile ? 'file' : 'paste'));
  if (isFile) {
    const dot = a.name.lastIndexOf('.');
    const ico = el('div', 'fico'); ico.appendChild(el('span', 'fext', (dot > 0 ? a.name.slice(dot + 1) : 'file').slice(0, 4)));
    c.appendChild(ico);
  }
  const t = el('div', 'atxt');
  const dot2 = a.name.lastIndexOf('.');
  const base = isFile ? ((dot2 > 0 ? a.name.slice(0, dot2) : a.name) || a.name) : ((a.text.split('\n').find(l => l.trim()) || 'Pasted text').trim());
  const title = el('div', 'atitle', base.slice(0, 80)); if (isFile) title.title = a.name;
  const sub = isFile ? fmtSize(a.size || new Blob([a.text]).size) : 'Pasted \u00b7 ' + a.text.split('\n').length.toLocaleString() + ' lines';
  t.append(title, el('div', 'asub', sub)); c.appendChild(t);
  if (onEdit) { const b = el('button', 'aedit'); b.type = 'button'; b.title = 'Edit'; b.innerHTML = ICON_EDIT; b.addEventListener('click', onEdit); c.appendChild(b); }
  if (onDel) { const x = el('button', 'adel', '\u00d7'); x.type = 'button'; x.title = 'Remove'; x.addEventListener('click', onDel); c.appendChild(x); }
  return c;
}
function renderTray() {
  const t = $('#tray'); t.innerHTML = ''; t.hidden = !atts.length;
  atts.forEach(a => t.appendChild(chipEl(a, a.kind === 'paste' ? () => editAtt(a) : null, () => { atts.splice(atts.indexOf(a), 1); renderTray(); updateSend(); })));
}
function editAtt(a) {
  openDlg(a.kind === 'paste' ? 'Edit pasted text' : 'Edit ' + a.name, body => {
    const t = document.createElement('textarea'); t.className = 'adlg'; t.value = a.text; body.appendChild(t);
    const s = el('button', 'primary dlg-btn', 'Save'); s.type = 'button';
    s.addEventListener('click', () => { a.text = t.value; if (!a.text.trim()) atts.splice(atts.indexOf(a), 1); renderTray(); updateSend(); $('#dlg').close(); });
    body.appendChild(s);
  }, true);
}
function addAtt(a) {
  const total = atts.reduce((n, x) => n + x.text.length, 0) + a.text.length;
  if (atts.length >= MAX_ATTS) return toast('You can attach up to ' + MAX_ATTS + ' items.');
  if (total > MAX_ATT_CHARS) return toast('That is about ' + Math.round(total / 4000) + 'k tokens, too much for one message. Attach fewer files or just the part you need.');
  atts.push(a); renderTray(); updateSend();
}
/* ---------- images ---------- */
function imageToJpeg(f) {
  return new Promise((ok, no) => {
    const reader = new FileReader();
    reader.onerror = no;
    reader.onload = () => {
      const img = new Image();
      img.onerror = no;
      img.onload = () => {
        const s = Math.min(1, 1568 / Math.max(img.naturalWidth, img.naturalHeight));
        const c = document.createElement('canvas');
        c.width = Math.max(1, Math.round(img.naturalWidth * s));
        c.height = Math.max(1, Math.round(img.naturalHeight * s));
        const x = c.getContext('2d');
        x.fillStyle = '#fff'; x.fillRect(0, 0, c.width, c.height);
        x.drawImage(img, 0, 0, c.width, c.height);
        const url = c.toDataURL('image/jpeg', 0.85);
        ok({ url, data: url.split(',')[1] });
      };
      img.src = reader.result;
    };
    reader.readAsDataURL(f);
  });
}
async function addImage(f) {
  const name = f.name || 'image.png';
  if (f.size > 15000000) return toast(name + ' is too big (max 15 MB).');
  if (atts.filter(a => a.kind === 'image').length >= 4) return toast('You can attach up to 4 images per message.');
  try {
    const im = await imageToJpeg(f);
    addAtt({ kind: 'image', name, mime: 'image/jpeg', data: im.data, url: im.url, text: '[Image: ' + name + ']' });
  } catch (e) { toast('Could not read ' + name + '.'); }
}
const imagesOf = m => (m.att || []).filter(a => a.kind === 'image').map(a => ({ mime: a.mime, data: a.data }));
function imgChip(a, onDel) {
  const c = el('div', 'achip imgchip');
  if (a.url) { const th = el('img', 'ithumb'); th.alt = a.name; th.src = a.url; c.appendChild(th); }
  const t = el('div', 'atxt');
  t.append(el('div', 'atitle', a.name.slice(0, 60)), el('div', 'asub', 'Image'));
  c.appendChild(t);
  if (onDel) { const x = el('button', 'adel', '\u00d7'); x.type = 'button'; x.title = 'Remove'; x.addEventListener('click', onDel); c.appendChild(x); }
  return c;
}
async function addFiles(files) {
  for (const f of files) {
    if (f.type && f.type.startsWith('image/')) { await addImage(f); continue; }
    if (f.size > MAX_FILE_BYTES) { toast(f.name + ' is too big (max 2 MB). Attach the part you need.'); continue; }
    let text = ''; try { text = await f.text(); } catch (e) { toast('Could not read ' + f.name + '.'); continue; }
    if (text.indexOf('\0') !== -1) { toast(f.name + ' is not a text or code file.'); continue; }
    if (!text.trim()) { toast(f.name + ' is empty.'); continue; }
    addAtt({ kind: 'file', name: f.name, size: f.size, text });
  }
}
const picker = document.createElement('input');
picker.type = 'file'; picker.multiple = true; picker.hidden = true;
picker.accept = 'image/*,.py,.js,.mjs,.ts,.tsx,.jsx,.html,.css,.scss,.json,.md,.txt,.log,.php,.java,.kt,.swift,.c,.h,.cpp,.hpp,.cs,.go,.rs,.rb,.lua,.dart,.scala,.r,.sql,.sh,.bat,.ps1,.yml,.yaml,.xml,.csv,.ini,.toml,.vue,.svelte,.tf,.proto,.graphql,.gradle,.env,text/*';
document.body.appendChild(picker);
picker.addEventListener('change', async () => { await addFiles([...picker.files]); picker.value = ''; });
input.addEventListener('paste', e => {
  const pics = [...((e.clipboardData && e.clipboardData.items) || [])].filter(i => i.kind === 'file' && i.type.startsWith('image/')).map(i => i.getAsFile()).filter(Boolean);
  if (pics.length) { e.preventDefault(); addFiles(pics); return; }
  const t = ((e.clipboardData || window.clipboardData).getData('text')) || '';
  if (t.length > 1500 || t.split('\n').length > 20) { e.preventDefault(); addAtt({ kind: 'paste', name: 'Pasted text', text: t }); }
});
['dragenter', 'dragover'].forEach(ev => form.addEventListener(ev, e => { if (e.dataTransfer && [...e.dataTransfer.types].includes('Files')) { e.preventDefault(); form.classList.add('drop'); } }));
['dragleave', 'drop'].forEach(ev => form.addEventListener(ev, () => form.classList.remove('drop')));
form.addEventListener('drop', e => { if (e.dataTransfer && e.dataTransfer.files.length) { e.preventDefault(); addFiles([...e.dataTransfer.files]); } });

/* ---------- start ---------- */
sendBtn.innerHTML = ICON_SEND;
/* ---------- + menu (upload, paste, mode) ---------- */
const plusBtn = $('#plusBtn');
const plusMenu = el('div', 'plus-menu'); plusMenu.hidden = true; document.body.appendChild(plusMenu);
const ICON_UP = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 16V4M7 9l5-5 5 5M4 16v3a1 1 0 001 1h14a1 1 0 001-1v-3"/></svg>';
const ICON_PASTE = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="3" width="8" height="4" rx="1"/><path d="M16 5h2a2 2 0 012 2v12a2 2 0 01-2 2H6a2 2 0 01-2-2V7a2 2 0 012-2h2"/></svg>';
const ICON_CHAT = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a8 8 0 01-11.6 7.1L4 20l1-4.4A8 8 0 1121 12z"/></svg>';
const ICON_CODE = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M16 18l6-6-6-6M8 6l-6 6 6 6"/></svg>';
const ICON_BUILD = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 00.3 1.8l.1.1a2 2 0 11-2.8 2.8l-.1-.1a1.7 1.7 0 00-1.8-.3 1.7 1.7 0 00-1 1.5V21a2 2 0 11-4 0v-.1a1.7 1.7 0 00-1.1-1.5 1.7 1.7 0 00-1.8.3l-.1.1a2 2 0 11-2.8-2.8l.1-.1a1.7 1.7 0 00.3-1.8 1.7 1.7 0 00-1.5-1H3a2 2 0 110-4h.1a1.7 1.7 0 001.5-1.1 1.7 1.7 0 00-.3-1.8l-.1-.1a2 2 0 112.8-2.8l.1.1a1.7 1.7 0 001.8.3H9a1.7 1.7 0 001-1.5V3a2 2 0 114 0v.1a1.7 1.7 0 001 1.5 1.7 1.7 0 001.8-.3l.1-.1a2 2 0 112.8 2.8l-.1.1a1.7 1.7 0 00-.3 1.8V9a1.7 1.7 0 001.5 1H21a2 2 0 110 4h-.1a1.7 1.7 0 00-1.5 1z"/></svg>';
const ICON_CHECK = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 6L9 17l-5-5"/></svg>';

function closePlus() { plusMenu.hidden = true; plusBtn.classList.remove('on'); }
function plusRow(icon, label, hint, fn, checked) {
  const r = el('button', 'plus-row'); r.type = 'button';
  r.innerHTML = '<span class="plus-ico">' + icon + '</span>';
  r.appendChild(el('span', 'plus-label', label));
  if (hint) r.appendChild(el('span', 'plus-hint', hint));
  if (checked) { const c = el('span', 'plus-check'); c.innerHTML = ICON_CHECK; r.appendChild(c); }
  r.addEventListener('click', () => { closePlus(); fn(); });
  return r;
}
async function pasteClipboard() {
  try {
    const t = await navigator.clipboard.readText();
    if (!t.trim()) return toast('Clipboard is empty.');
    addAtt({ kind: 'paste', name: 'Pasted text', text: t });
  } catch (e) { toast('Allow clipboard access, or press Ctrl+V in the message box.'); }
}
function openPlus() {
  if (busy) return;
  plusMenu.innerHTML = '';
  const m = activeChat().mode || 'chat';
  plusMenu.appendChild(plusRow(ICON_UP, 'Upload files', 'Ctrl+U', () => picker.click()));
  plusMenu.appendChild(plusRow(ICON_PASTE, 'Paste from clipboard', '', pasteClipboard));
  plusMenu.appendChild(el('div', 'plus-sep'));
  plusMenu.appendChild(plusRow(ICON_CHAT, 'Chat', '', () => setMode('chat'), m === 'chat'));
  plusMenu.appendChild(plusRow(ICON_CODE, 'Code', '', () => setMode('code'), m === 'code'));
  if (cfg.plan === 'owner') plusMenu.appendChild(plusRow(ICON_BUILD, 'Build', '', () => setMode('self'), m === 'self'));
  plusMenu.hidden = false; plusBtn.classList.add('on');
  const b = plusBtn.getBoundingClientRect(), h = plusMenu.offsetHeight, w = plusMenu.offsetWidth;
  plusMenu.style.left = Math.max(8, Math.min(innerWidth - w - 8, b.left)) + 'px';
  plusMenu.style.top = Math.max(8, b.top - h - 8) + 'px';
}
plusBtn.addEventListener('click', e => { e.stopPropagation(); if (plusMenu.hidden) openPlus(); else closePlus(); });
document.addEventListener('click', e => { if (!e.target.closest('#plusMenu') && !e.target.closest('#plusBtn')) closePlus(); });
document.addEventListener('keydown', e => {
  if (e.key === 'Escape') closePlus();
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'u' && !busy) { e.preventDefault(); picker.click(); }
});

(() => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition, mic = $('#micBtn');
  if (!SR) return; mic.hidden = false;
  let rec = null, base = '';
  mic.addEventListener('click', () => {
    if (rec) { rec.stop(); return; }
    rec = new SR(); rec.interimResults = true; rec.continuous = true; base = input.value ? input.value.replace(/\s*$/, ' ') : '';
    rec.onresult = e => { let t = ''; for (let i = 0; i < e.results.length; i++) t += e.results[i][0].transcript; input.value = base + t; input.dispatchEvent(new Event('input')); };
    rec.onend = () => { rec = null; mic.classList.remove('rec'); };
    rec.onerror = () => { rec = null; mic.classList.remove('rec'); };
    mic.classList.add('rec'); try { rec.start(); } catch (e) { rec = null; mic.classList.remove('rec'); }
  });
})();
(async function boot() {
  try { const r = await fetch('/api/me'); const d = await r.json(); cfg.clientId = d.googleClientId || ''; cfg.allowGuest = d.allowGuest !== false; applyMe(d); user = d.user; } catch (e) {}
  if (user) showApp(); else showLogin();
})();
</script>
</body>
</html>
"""


# ------------------------------------------------------------------ server
# ---------------------------------------------------------------------------
# Admin: saved keys, editable limits, usage stats, blocked users (all owner-only)
# ---------------------------------------------------------------------------
_HERE = Path(__file__).resolve().parent
KEYS_FILE = Path(os.environ.get("KEYS_FILE") or (_HERE / "keys.json"))
SETTINGS_FILE = Path(os.environ.get("SETTINGS_FILE") or (_HERE / "settings.json"))
USERS_FILE = Path(os.environ.get("USERS_FILE") or (_HERE / "users.json"))
STATS_FILE = Path(os.environ.get("STATS_FILE") or (_HERE / "stats.json"))

PROVIDER_ORDER = ["groq", "anthropic"]
ADMIN_PROVIDER_NAMES = {"groq": "Groq (free models)", **PROVIDER_NAMES}
_keys_lock = threading.Lock()
_active_keys = {}  # provider -> (key, "environment" | "saved in admin panel")


def _atomic_json(path, obj, private=False):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1), encoding="utf-8")
    if private:
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
    tmp.replace(path)


def _read_json_file(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _env_key(prov):
    if prov == "groq":
        return (os.environ.get("GROQ_API_KEY") or "").strip()
    spec = _PAID[prov]
    return os.environ.get(spec["env"], "").strip() 


def _build_provider(prov, key):
    """(Re)create one provider's client. Returns an error string, or '' when fine."""
    global client, API_KEY, CLAUDE_ERRORS, claude
    if prov == "groq":
        API_KEY = key or None
        client = OpenAI(api_key=key, base_url=BASE_URL, timeout=180.0, max_retries=0) if key else None
        return ""
    spec = _PAID[prov]
    if not key:
        paid_clients.pop(prov, None)
    elif prov == "anthropic":
        try:
            import anthropic
        except ImportError:
            return "Claude models need one more package. Run:  python -m pip install anthropic   then restart."
        paid_clients[prov] = anthropic.Anthropic(api_key=key, timeout=300.0, max_retries=0)
        CLAUDE_ERRORS = (anthropic.APIError,)
    claude = paid_clients.get("anthropic")
    return ""


def _saved_keys():
    d = _read_json_file(KEYS_FILE, {})
    return d if isinstance(d, dict) else {}


def init_keys():
    """Record which keys came from the environment, then let keys saved in the admin panel take over."""
    for prov in PROVIDER_ORDER:
        k = _env_key(prov)
        if k:
            _active_keys[prov] = (k, "environment")
    for prov, k in _saved_keys().items():
        if prov in PROVIDER_ORDER and isinstance(k, str) and k.strip():
            if not _build_provider(prov, k.strip()):
                _active_keys[prov] = (k.strip(), "saved in admin panel")


def set_saved_key(prov, key):
    """key='' removes the saved key (falls back to the environment variable, if any). Returns an error string or ''."""
    if prov not in PROVIDER_ORDER:
        return "Unknown provider."
    key = (key or "").strip()
    if key and (len(key) < 12 or len(key) > 400 or any(c.isspace() for c in key)):
        return "That does not look like an API key (it has spaces or is the wrong length)."
    with _keys_lock:
        saved = _saved_keys()
        if key:
            err = _build_provider(prov, key)
            if err:
                return err
            saved[prov] = key
            _active_keys[prov] = (key, "saved in admin panel")
        else:
            saved.pop(prov, None)
            env = _env_key(prov)
            _build_provider(prov, env)
            if env:
                _active_keys[prov] = (env, "environment")
            else:
                _active_keys.pop(prov, None)
        _atomic_json(KEYS_FILE, saved, private=True)
    return ""


def key_status():
    out = []
    for prov in PROVIDER_ORDER:
        k, src = _active_keys.get(prov, ("", ""))
        out.append({"id": prov, "name": ADMIN_PROVIDER_NAMES[prov], "configured": bool(k), "source": src,
                    "hint": ("••••" + k[-4:]) if len(k) >= 12 else ("••••" if k else ""),
                    "canRemove": prov in _saved_keys()})
    return out


# editable limits: name -> (minimum, maximum)
SETTINGS_FIELDS = {"RATE_PER_MIN": (1, 1000), "IP_RATE_PER_MIN": (1, 5000), "DAILY_LIMIT": (1, 100000),
                   "PAID_DAILY_LIMIT": (0, 100000), "QUEUE_WAIT": (1, 120)}
SETTINGS_DEFAULTS = {k: globals()[k] for k in SETTINGS_FIELDS}


def init_settings():
    saved = _read_json_file(SETTINGS_FILE, {})
    for k, v in (saved.items() if isinstance(saved, dict) else []):
        if k in SETTINGS_FIELDS and isinstance(v, int) and not isinstance(v, bool) and SETTINGS_FIELDS[k][0] <= v <= SETTINGS_FIELDS[k][1]:
            globals()[k] = v


def save_settings(values):
    clean = {}
    for k, v in values.items():
        if k not in SETTINGS_FIELDS:
            continue
        try:
            n = int(v)
        except (TypeError, ValueError):
            return f"{k} must be a whole number."
        lo, hi = SETTINGS_FIELDS[k]
        if not lo <= n <= hi:
            return f"{k} must be between {lo} and {hi}."
        clean[k] = n
    for k, n in clean.items():
        globals()[k] = n
    _atomic_json(SETTINGS_FILE, {k: globals()[k] for k in SETTINGS_FIELDS})
    return ""


# usage stats + users seen
_st_lock = threading.Lock()
_users = {}
_days = {}
_errors = deque(maxlen=60)
_st_dirty = False
_st_last = 0.0
MAX_USERS = 5000


def _today():
    return time.strftime("%Y-%m-%d")


def init_stats():
    global _users, _days
    u = _read_json_file(USERS_FILE, {})
    d = _read_json_file(STATS_FILE, {})
    _users = u if isinstance(u, dict) else {}
    _days = d if isinstance(d, dict) else {}


def _flush_locked(force=False):
    global _st_dirty, _st_last
    if not _st_dirty or (not force and time.time() - _st_last < 10):
        return
    try:
        _atomic_json(USERS_FILE, _users)
        _atomic_json(STATS_FILE, _days)
        _st_dirty, _st_last = False, time.time()
    except OSError as e:
        print(f"[stats] could not save: {e}")


def flush_stats():
    with _st_lock:
        _flush_locked(force=True)


def _user_rec(session):
    sub = session["sub"]
    now = int(time.time())
    u = _users.get(sub)
    if u is None:
        if len(_users) >= MAX_USERS:  # forget the least recently seen guest (never blocked people or Google users)
            old = sorted((v.get("last", 0), k) for k, v in _users.items() if not v.get("email") and not v.get("blocked"))
            for _, k in old[:max(1, MAX_USERS // 20)]:
                _users.pop(k, None)
        u = _users[sub] = {"first": now, "msgs": 0, "day": _today(), "today": 0, "blocked": False}
    u["last"] = now
    u["name"] = str(session.get("name") or "")[:60]
    u["email"] = str(session.get("email") or "")[:120]
    return u


def touch_user(session):
    global _st_dirty
    if not session:
        return
    with _st_lock:
        _user_rec(session)
        _st_dirty = True
        _flush_locked()


def is_blocked(sub):
    with _st_lock:
        return bool((_users.get(sub) or {}).get("blocked"))


def set_blocked(sub, flag):
    global _st_dirty
    with _st_lock:
        if sub not in _users:
            return False
        _users[sub]["blocked"] = bool(flag)
        _st_dirty = True
        _flush_locked(force=True)
    return True


def record_chat(session, entry, plan, problem):
    global _st_dirty
    day = _today()
    with _st_lock:
        u = _user_rec(session)
        if u.get("day") != day:
            u["day"], u["today"] = day, 0
        u["msgs"] += 1
        u["today"] += 1
        d = _days.setdefault(day, {"msgs": 0, "errors": 0, "premium": 0, "models": {}, "users": []})
        d["msgs"] += 1
        d["models"][entry["id"]] = d["models"].get(entry["id"], 0) + 1
        if entry["premium"]:
            d["premium"] += 1
        if session["sub"] not in d["users"] and len(d["users"]) < MAX_USERS:
            d["users"].append(session["sub"])
        if problem:
            d["errors"] += 1
            _errors.append({"t": int(time.time()), "who": (u["email"] or u["name"] or session["sub"])[:60],
                            "model": entry["label"], "msg": str(problem)[:200]})
        for k in sorted(_days)[:-30]:
            del _days[k]
        _st_dirty = True
        _flush_locked()


def admin_stats():
    today = _today()
    with _st_lock:
        days = {k: {"msgs": v.get("msgs", 0), "errors": v.get("errors", 0), "premium": v.get("premium", 0),
                    "users": len(v.get("users", [])), "models": dict(v.get("models", {}))} for k, v in _days.items()}
        users = [dict(sub=k, **v) for k, v in _users.items()]
        errs = list(_errors)
    series, models_today, models_all = [], {}, {}
    for i in range(13, -1, -1):
        k = time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400))
        d = days.get(k, {"msgs": 0, "errors": 0, "premium": 0, "users": 0, "models": {}})
        series.append({"day": k, "msgs": d["msgs"], "errors": d["errors"], "users": d["users"]})
        for m, n in d["models"].items():
            models_all[m] = models_all.get(m, 0) + n
            if k == today:
                models_today[m] = models_today.get(m, 0) + n
    label = lambda m: (CATALOG.get(m) or {}).get("label", m)
    t = days.get(today, {"msgs": 0, "errors": 0, "premium": 0, "users": 0})
    rows = []
    for u in users:
        plan = plan_of({"email": u.get("email", ""), "sub": u["sub"]})
        rows.append({"sub": u["sub"], "name": u.get("name", ""), "email": u.get("email", ""), "plan": plan,
                     "guest": not u.get("email"), "msgs": u.get("msgs", 0), "today": u.get("today", 0) if u.get("day") == today else 0,
                     "first": u.get("first", 0), "last": u.get("last", 0), "blocked": bool(u.get("blocked"))})
    rows.sort(key=lambda r: -r["last"])
    prem = premium_list()
    now = time.time()
    with _cooldown_lock:
        cooling = {m: int(t_ - now) for m, t_ in _cooldown.items() if t_ > now}
    prov = []
    for ks in key_status():
        if ks["id"] == "groq":
            models, ok = MODELS, client is not None
        else:
            models, ok = _PAID[ks["id"]]["list"], ks["id"] in paid_clients
        prov.append(dict(ks, ready=ok, models=[{"id": m, "cooling": cooling.get(m, 0)} for m in models]))
    return {
        "now": int(now), "today": {"msgs": t["msgs"], "errors": t["errors"], "premium": t["premium"], "users": t["users"]},
        "series": series,
        "models": {"today": [{"label": label(m), "n": n} for m, n in sorted(models_today.items(), key=lambda x: -x[1])],
                   "days14": [{"label": label(m), "n": n} for m, n in sorted(models_all.items(), key=lambda x: -x[1])]},
        "totals": {"users": len(rows), "google": sum(1 for r in rows if not r["guest"]), "guests": sum(1 for r in rows if r["guest"]),
                   "blocked": sum(1 for r in rows if r["blocked"]), "premium": sum(1 for p in prem if not p["expired"])},
        "online": {"active": _active, "max": MAX_CONCURRENT},
        "users": rows[:500], "premium": prem, "errors": list(reversed(errs)), "providers": prov,
        "settings": {k: {"value": globals()[k], "default": SETTINGS_DEFAULTS[k], "min": SETTINGS_FIELDS[k][0], "max": SETTINGS_FIELDS[k][1]} for k in SETTINGS_FIELDS},
        "info": {"maxConcurrent": MAX_CONCURRENT, "google": bool(GOOGLE_CLIENT_ID), "guests": ALLOW_GUEST,
                 "owners": sorted(OWNER_EMAILS), "paddle": PADDLE_ON, "paddleEnv": PADDLE_ENV, "publicUrl": PUBLIC_URL,
                 "chain": MODELS, "port": PORT},
    }


ADMIN_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dost admin</title>
<link rel="icon" type="image/png" href="/dost-ai-icon.png">
<style>
:root{color-scheme:dark;--bg:#080a16;--panel:#10142a;--panel2:#191e3b;--border:rgba(91,115,255,.18);--text:#eceef5;--muted:#99a8cf;--accent:#7c5cff;--accent2:#2dd4ff;--good:#34d399;--bad:#f87171;--warn:#fbbf24;--grad:linear-gradient(135deg,#7c5cff,#2dd4ff)}
@media(prefers-color-scheme:light){:root{color-scheme:light;--bg:#f3f4fa;--panel:#fff;--panel2:#eef0f7;--border:rgba(20,25,50,.12);--text:#161a28;--muted:#667085}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
a{color:var(--accent2)}button,input,select{font:inherit;color:inherit}
header{display:flex;align-items:center;gap:14px;padding:14px 20px;border-bottom:1px solid var(--border);position:sticky;top:0;background:var(--bg);z-index:5;flex-wrap:wrap}
header h1{font-size:18px;margin:0;display:flex;align-items:center;gap:10px}
.logo{width:30px;height:30px;border-radius:9px;display:grid;place-items:center;overflow:hidden}
.logo img{display:block;width:100%;height:100%;object-fit:contain}
.sp{flex:1}.tabs{display:flex;gap:4px;flex-wrap:wrap}
.tab{background:none;border:0;padding:8px 14px;border-radius:10px;color:var(--muted);cursor:pointer}
.tab.on{background:var(--panel2);color:var(--text)}
main{max-width:1150px;margin:0 auto;padding:20px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px;margin-bottom:18px}
.tile,.card{background:var(--panel);border:1px solid var(--border);border-radius:16px;padding:16px}
.tile b{display:block;font-size:28px;letter-spacing:-.02em}.tile span{color:var(--muted);font-size:13px}
.card{margin-bottom:16px}.card h2{margin:0 0 12px;font-size:16px}.card h3{margin:14px 0 6px;font-size:14px}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:16px}@media(max-width:800px){.grid2{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;color:var(--muted);font-weight:500;padding:8px;border-bottom:1px solid var(--border);white-space:nowrap}
td{padding:9px 8px;border-bottom:1px solid var(--border);vertical-align:middle}
.scroll{overflow-x:auto}
.pill{display:inline-block;padding:2px 9px;border-radius:99px;font-size:12px;font-weight:600;background:var(--panel2);color:var(--muted)}
.pill.owner{background:rgba(124,92,255,.2);color:#b4a2ff}.pill.premium{background:rgba(45,212,255,.18);color:var(--accent2)}
.pill.ok{background:rgba(52,211,153,.18);color:var(--good)}.pill.bad{background:rgba(248,113,113,.18);color:var(--bad)}.pill.warn{background:rgba(251,191,36,.18);color:var(--warn)}
.btn{border:1px solid var(--border);background:var(--panel2);border-radius:10px;padding:6px 12px;cursor:pointer;font-size:13px}
.btn:hover{border-color:var(--accent)}.btn.pri{background:var(--grad);border:0;color:#fff;font-weight:600}.btn.dng{color:var(--bad)}
.btn:disabled{opacity:.5;cursor:default}
input,select{background:var(--panel2);border:1px solid var(--border);border-radius:10px;padding:8px 11px;min-width:0}
input:focus,select:focus{outline:2px solid rgba(124,92,255,.5)}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.muted{color:var(--muted)}.small{font-size:13px}
.bars{display:flex;align-items:flex-end;gap:6px;height:150px;padding-top:8px}
.bar{flex:1;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;gap:4px;height:100%;min-width:0}
.bar i{display:block;width:100%;border-radius:6px 6px 2px 2px;background:var(--grad);min-height:2px}
.bar small{font-size:10px;color:var(--muted);white-space:nowrap}
.prov{display:grid;grid-template-columns:1fr;gap:10px}
.msg{padding:10px 14px;border-radius:12px;margin-bottom:14px;font-size:14px}
.msg.warn{background:rgba(251,191,36,.12);border:1px solid rgba(251,191,36,.35)}
.msg.err{background:rgba(248,113,113,.12);border:1px solid rgba(248,113,113,.35)}
.msg.ok{background:rgba(52,211,153,.12);border:1px solid rgba(52,211,153,.35)}
.field{display:grid;grid-template-columns:minmax(150px,220px) 130px 1fr;gap:10px;align-items:center;padding:8px 0;border-bottom:1px solid var(--border)}
@media(max-width:640px){.field{grid-template-columns:1fr 100px}.field .muted{grid-column:1/-1}}
#gate{max-width:520px;margin:80px auto;text-align:center;padding:0 20px}
[hidden]{display:none!important}
main{max-width:1420px}
.tiles{grid-template-columns:repeat(6,minmax(0,1fr));gap:14px}
.tile,.card{background:linear-gradient(145deg,var(--panel2),var(--panel));border-color:var(--border);box-shadow:0 8px 24px rgba(0,0,0,.12)}
.tile{min-height:110px;display:grid;grid-template-columns:44px minmax(0,1fr);grid-template-rows:auto auto;align-content:center;column-gap:12px;row-gap:2px;padding:16px 18px}
.tile span.tile-icon{grid-column:1;grid-row:1/3;width:40px;font-size:30px;line-height:1;filter:drop-shadow(0 0 10px rgba(67,156,255,.35))}
.tile b{grid-column:2;grid-row:1;font-size:29px;line-height:1.15}
.tile span.tile-label{grid-column:2;grid-row:2;line-height:1.35}
.card{border-radius:17px}
.card h2{font-size:17px}
.bars{height:150px;gap:6px;position:relative;background:repeating-linear-gradient(to bottom,rgba(102,127,204,.12) 0,rgba(102,127,204,.12) 1px,transparent 1px,transparent 33.333%);border-bottom:1px solid rgba(45,212,255,.5)}
.bar{position:relative;z-index:1}
.bar i{width:8px;height:6px;border-radius:50%;background:var(--grad);box-shadow:0 0 7px rgba(45,212,255,.5)}
.bar.has-messages i{width:100%;border-radius:6px 6px 2px 2px;box-shadow:0 0 12px rgba(45,212,255,.2)}
.bar small{font-size:10px}
.chart{display:grid;grid-template-columns:28px minmax(0,1fr);gap:8px}
.chart-axis{display:flex;flex-direction:column;justify-content:space-between;padding:8px 0 22px;color:var(--muted);font-size:11px;text-align:right}
.bar-value{color:var(--accent2)!important;font-size:10px!important}
@media(max-width:1050px){.tiles{grid-template-columns:repeat(4,minmax(0,1fr))}}
@media(max-width:640px){main{padding:14px}.tiles{grid-template-columns:repeat(2,minmax(0,1fr));gap:9px}.tile{min-height:100px;padding:13px}.tile span.tile-icon{font-size:26px;width:34px}.tile{grid-template-columns:36px minmax(0,1fr);column-gap:8px}.tile b{font-size:25px}.chart{grid-template-columns:22px minmax(0,1fr);gap:5px}.bars{gap:3px}.bar small{font-size:9px}}
</style></head><body>
<div id="gate" hidden><h2>Owner only</h2><p class="muted" id="gateMsg"></p><p><a href="/">Back to Dost</a></p></div>
<div id="app" hidden>
<header><h1><span class="logo"><img src="/dost-ai-icon.png" alt=""></span>Dost admin</h1>
<nav class="tabs" id="tabs"></nav><span class="sp"></span><span class="muted small" id="stamp"></span><a href="/" class="small">&larr; Back to Dost</a></header>
<main id="main"></main></div>
<script>
const $ = (s, r = document) => r.querySelector(s);
const el = (t, c, x) => { const e = document.createElement(t); if (c) e.className = c; if (x != null) e.textContent = x; return e; };
const TABS = [['overview', 'Overview'], ['users', 'Users'], ['premium', 'Premium'], ['models', 'Models & keys'], ['settings', 'Settings']];
let D = null, tab = (location.hash || '#overview').slice(1), notice = null, busy = false, filter = { q: '', f: 'all' };
if (!TABS.some(t => t[0] === tab)) tab = 'overview';

async function api(path, body) {
  const r = await fetch(path, body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : undefined);
  let j = {}; try { j = await r.json(); } catch (e) {}
  if (r.status === 401 || r.status === 403) throw Object.assign(new Error(j.error || 'Owner only'), { auth: true });
  if (!r.ok) throw new Error(j.error || 'Something went wrong');
  return j;
}
function gate(msg) { $('#app').hidden = true; $('#gate').hidden = false; $('#gateMsg').textContent = msg; }
async function load() {
  try { D = await api('/api/admin/stats'); } catch (e) {
    if (e.auth) return gate('Sign in to Dost with the Google account listed in OWNER_EMAILS to open this page.');
    return; }
  $('#gate').hidden = true; $('#app').hidden = false;
  $('#stamp').textContent = 'Updated @ ' + new Date().toLocaleTimeString();
  render();
}
const ago = t => { if (!t) return 'never'; const s = Math.max(0, Math.floor(Date.now() / 1000 - t)); if (s < 60) return 'just now'; if (s < 3600) return Math.floor(s / 60) + ' min ago'; if (s < 86400) return Math.floor(s / 3600) + ' h ago'; return Math.floor(s / 86400) + ' d ago'; };
const dateOf = t => t ? new Date(t * 1000).toLocaleDateString() : '';
const num = n => Number(n).toLocaleString();
function pill(text, cls) { return el('span', 'pill ' + (cls || ''), text); }
function btn(text, fn, cls) { const b = el('button', 'btn ' + (cls || ''), text); b.type = 'button'; b.addEventListener('click', async () => { if (b.disabled) return; b.disabled = true; try { await fn(); } catch (e) { say(e.message, 'err'); } b.disabled = false; }); return b; }
function say(text, kind) { notice = text ? { text, kind: kind || 'ok' } : null; if (D) render(); }
function table(heads, rows) {
  const w = el('div', 'scroll'), t = el('table'), th = el('tr');
  heads.forEach(h => th.appendChild(el('th', '', h))); const hd = el('thead'); hd.appendChild(th); t.appendChild(hd);
  const tb = el('tbody'); rows.forEach(r => { const tr = el('tr'); r.forEach(c => { const td = el('td'); if (c instanceof Node) td.appendChild(c); else td.textContent = c == null ? '' : String(c); tr.appendChild(td); }); tb.appendChild(tr); });
  t.appendChild(tb); w.appendChild(t); return w;
}
function card(title, ...kids) { const c = el('div', 'card'); if (title) c.appendChild(el('h2', '', title)); kids.forEach(k => c.appendChild(k)); return c; }

function render() {
  const tabs = $('#tabs'); tabs.innerHTML = '';
  TABS.forEach(([id, name]) => { const b = el('button', 'tab' + (id === tab ? ' on' : ''), name); b.type = 'button'; b.addEventListener('click', () => { tab = id; location.hash = id; render(); }); tabs.appendChild(b); });
  const m = $('#main'); const keep = document.activeElement && document.activeElement.dataset && document.activeElement.dataset.keep;
  m.innerHTML = '';
  if (notice) m.appendChild(el('div', 'msg ' + notice.kind, notice.text));
  ({ overview, users, premium, models, settings }[tab])(m);
  if (keep) { const n = m.querySelector('[data-keep="' + keep + '"]'); if (n) { n.focus(); try { n.setSelectionRange(n.value.length, n.value.length); } catch (e) {} } }
}

function overview(m) {
  const t = D.today, tl = D.totals;
  const tiles = el('div', 'tiles');
  [['💬', num(t.msgs), 'Messages today'], ['👥', num(t.users), 'Active people today'],
   ['💵', num(t.premium), 'Premium-model messages today'], ['🗓️', num(t.errors), 'Errors today'],
   ['⚡', D.online.active + ' / ' + D.online.max, 'Replies being written now'], ['🛡️', num(tl.users), 'People seen in total'],
   ['👑', num(tl.premium), 'Premium members'], ['🚫', num(tl.blocked), 'Blocked']
  ].forEach(([icon, value, label]) => {
    const x = el('div', 'tile'), glyph = el('span', 'tile-icon', icon);
    glyph.setAttribute('aria-hidden', 'true');
    x.append(glyph, el('b', '', value), el('span', 'tile-label', label));
    tiles.appendChild(x);
  });
  m.appendChild(tiles);
  const max = Math.max(5, Math.ceil(Math.max(0, ...D.series.map(s => s.msgs)) / 5) * 5);
  const chart = el('div', 'chart'), axis = el('div', 'chart-axis'), bars = el('div', 'bars');
  [max, Math.round(max * 2 / 3), Math.round(max / 3), 0].forEach(v => axis.appendChild(el('span', '', num(v))));
  D.series.forEach(s => {
    const b = el('div', 'bar'); b.title = s.day + ': ' + s.msgs + ' messages, ' + s.users + ' people, ' + s.errors + ' errors';
    if (s.msgs) { b.classList.add('has-messages'); b.appendChild(el('small', 'bar-value', '+' + num(s.msgs))); }
    const i = el('i'); i.style.height = Math.max(s.msgs ? 5 : 6, Math.round(s.msgs / max * 105)) + 'px';
    b.append(i, el('small', '', s.day.slice(5))); bars.appendChild(b);
  });
  chart.append(axis, bars);
  m.appendChild(card('📊 Messages, last 14 days', chart));
  const g = el('div', 'grid2');
  const mt = D.models.days14.length ? table(['Model', 'Today', 'Last 14 days'], D.models.days14.map(r => [r.label, (D.models.today.find(x => x.label === r.label) || { n: 0 }).n, r.n])) : el('p', 'muted', 'No messages yet.');
  g.appendChild(card('👥 Which models people use', mt));
  const er = D.errors.length ? table(['When', 'Who', 'Model', 'What happened'], D.errors.slice(0, 12).map(e => [ago(e.t), e.who, e.model, e.msg])) : el('p', 'muted', 'No errors since the server started.');
  g.appendChild(card('⚠️ Recent errors', er)); m.appendChild(g);
}

function users(m) {
  const bar = el('div', 'row'); bar.style.marginBottom = '12px';
  const q = el('input'); q.placeholder = 'Search name or email'; q.value = filter.q; q.dataset.keep = 'q'; q.addEventListener('input', () => { filter.q = q.value; render(); });
  const f = el('select'); [['all', 'Everyone'], ['google', 'Google accounts'], ['guest', 'Guests'], ['premium', 'Premium and owner'], ['blocked', 'Blocked']].forEach(([v, n]) => { const o = el('option', '', n); o.value = v; f.appendChild(o); }); f.value = filter.f;
  f.addEventListener('change', () => { filter.f = f.value; render(); });
  bar.append(q, f); bar.appendChild(el('span', 'muted small', 'Showing the 500 most recent people.'));
  const rows = D.users.filter(u => {
    const s = (u.name + ' ' + u.email).toLowerCase(); if (filter.q && !s.includes(filter.q.toLowerCase())) return false;
    return { all: true, google: !u.guest, guest: u.guest, premium: u.plan !== 'free', blocked: u.blocked }[filter.f];
  }).map(u => {
    const who = el('div'); who.appendChild(el('div', '', u.name || '(no name)')); who.appendChild(el('div', 'muted small', u.email || 'guest'));
    const acts = el('div', 'row');
    if (u.email && u.plan === 'free') acts.appendChild(btn('Give Premium', async () => { await api('/api/admin/premium', { action: 'grant', email: u.email, days: 30 }); say('Premium given to ' + u.email + ' for 30 days.'); await load(); }));
    if (u.email && u.plan === 'premium') acts.appendChild(btn('Remove Premium', async () => { await api('/api/admin/premium', { action: 'revoke', email: u.email }); say('Premium removed.'); await load(); }, 'dng'));
    if (u.plan !== 'owner') acts.appendChild(btn(u.blocked ? 'Unblock' : 'Block', async () => { await api('/api/admin/block', { sub: u.sub, blocked: !u.blocked }); say(u.blocked ? 'Unblocked.' : 'Blocked. They can still open Dost but cannot chat.'); await load(); }, u.blocked ? '' : 'dng'));
    return [who, u.blocked ? pill('blocked', 'bad') : pill(u.plan, u.plan), num(u.today), num(u.msgs), ago(u.last), dateOf(u.first), acts];
  });
  m.appendChild(card('People', bar, rows.length ? table(['Person', 'Plan', 'Today', 'Total', 'Last seen', 'Joined', ''], rows) : el('p', 'muted', 'Nobody matches.')));
  m.appendChild(el('p', 'muted small', 'Tip: blocking a guest only blocks that guest name. For real control, turn guests off (ALLOW_GUEST=0) and block Google accounts.'));
}

function premium(m) {
  const form = el('div', 'row'), em = el('input'); em.type = 'email'; em.placeholder = 'customer@gmail.com'; em.style.flex = '1'; em.style.minWidth = '220px'; em.dataset.keep = 'pe';
  const dur = el('select'); [['30', '30 days'], ['90', '90 days'], ['365', '1 year'], ['0', 'Forever']].forEach(([v, n]) => { const o = el('option', '', n); o.value = v; dur.appendChild(o); });
  form.append(em, dur, btn('Give Premium', async () => { const e = em.value.trim().toLowerCase(); if (!e) return say('Type an email first.', 'err'); await api('/api/admin/premium', { action: 'grant', email: e, days: parseInt(dur.value, 10) }); say('Premium given to ' + e + '.'); await load(); }, 'pri'));
  m.appendChild(card('Give Premium', form, el('p', 'muted small', 'Use the same email the person signs in with on Google. If you use Paddle, payments add people here automatically.')));
  const rows = D.premium.map(p => [p.email, p.until ? dateOf(p.until) : 'Forever', p.expired ? pill('expired', 'warn') : pill('active', 'ok'), btn('Remove', async () => { await api('/api/admin/premium', { action: 'revoke', email: p.email }); say('Removed ' + p.email + '.'); await load(); }, 'dng')]);
  m.appendChild(card('Premium members (' + D.premium.length + ')', rows.length ? table(['Email', 'Ends', 'Status', ''], rows) : el('p', 'muted', 'Nobody yet.')));
}

function models(m) {
  const secure = location.protocol === 'https:' || ['localhost', '127.0.0.1'].includes(location.hostname);
  if (!secure) m.appendChild(el('div', 'msg warn', 'This page is not using https. Anything you type here, including API keys, could be seen by others on the network. Open the admin panel on localhost or over https before saving keys.'));
  m.appendChild(el('p', 'muted small', 'Paste an API key and press Save: it works straight away, with no restart. Keys are stored in keys.json next to dost_web.py (keep that file private, and never share or upload the folder). Saved keys are never shown again, only the last 4 characters.'));
  const prov = el('div', 'prov');
  D.providers.forEach(p => {
    const c = el('div', 'card'); const top = el('div', 'row'); top.appendChild(el('h2', '', p.name)); top.style.marginBottom = '4px';
    top.appendChild(p.ready ? pill('on' + (p.source ? ' · ' + p.source : ''), 'ok') : pill('not set', 'bad'));
    if (p.hint) top.appendChild(el('span', 'muted small', p.hint)); c.appendChild(top);
    const f = el('div', 'row'), k = el('input'); k.type = 'password'; k.autocomplete = 'off'; k.placeholder = p.ready ? 'Paste a new key to replace it' : 'Paste API key'; k.style.flex = '1'; k.style.minWidth = '220px'; k.dataset.keep = 'k' + p.id;
    f.append(k, btn('Save key', async () => { const v = k.value.trim(); if (!v) return say('Paste a key first.', 'err'); await api('/api/admin/key', { provider: p.id, key: v }); k.value = ''; say(p.name + ' key saved and active.'); await load(); }, 'pri'));
    if (p.canRemove) f.appendChild(btn('Remove saved key', async () => { await api('/api/admin/key', { provider: p.id, key: '' }); say('Saved key removed.'); await load(); }, 'dng'));
    c.appendChild(f);
    const ms = el('div', 'row small'); ms.style.marginTop = '10px'; ms.appendChild(el('span', 'muted', 'Models:'));
    p.models.forEach(x => ms.appendChild(pill(x.id + (x.cooling ? ' (resting ' + x.cooling + 's)' : ''), x.cooling ? 'warn' : '')));
    c.appendChild(ms); prov.appendChild(c);
  });
  m.appendChild(prov);
  m.appendChild(el('p', 'muted small', 'Premium models are shown to Premium people and the owner only when their provider has a key. To change which Claude model names are used, set CLAUDE_MODELS and restart.'));
}

const LABELS = { RATE_PER_MIN: ['Messages per minute, per person', 'Stops very fast sending'], IP_RATE_PER_MIN: ['Messages per minute, per network address', 'Counts everyone behind one Wi-Fi together'],
  DAILY_LIMIT: ['Messages per day, per person', 'Applies to every model'], PAID_DAILY_LIMIT: ['Premium-model messages per day, per Premium person', 'The owner is never limited. 0 blocks premium models for paying users.'],
  QUEUE_WAIT: ['Seconds a message waits when busy', 'After this, people see the "busy" message'] };
function settings(m) {
  const vals = {}, c = el('div', 'card'); c.appendChild(el('h2', '', 'Limits'));
  Object.keys(D.settings).forEach(k => { const s = D.settings[k], r = el('div', 'field'), i = el('input'); i.type = 'number'; i.min = s.min; i.max = s.max; i.value = s.value; i.dataset.keep = 's' + k; vals[k] = i;
    const l = el('div'); l.appendChild(el('div', '', LABELS[k][0])); l.appendChild(el('div', 'muted small', 'Default ' + s.default));
    r.append(l, i, el('div', 'muted small', LABELS[k][1])); c.appendChild(r); });
  const row = el('div', 'row'); row.style.marginTop = '14px';
  row.appendChild(btn('Save limits', async () => { const body = {}; Object.keys(vals).forEach(k => body[k] = vals[k].value); await api('/api/admin/settings', body); say('Limits saved. They apply immediately.'); await load(); }, 'pri'));
  c.appendChild(row); m.appendChild(c);
  const i = D.info, rows = [['Replies at once (restart to change)', i.maxConcurrent], ['Free model order', i.chain.join('  →  ')], ['Google sign-in', i.google ? 'On' : 'Off'], ['Guest sign-in', i.guests ? 'On' : 'Off'],
    ['Owner emails', i.owners.join(', ') || 'none'], ['Paddle payments', i.paddle ? 'On (' + i.paddleEnv + ')' : 'Off'], ['Public address', i.publicUrl || 'not set (local only)']];
  m.appendChild(card('Server info (read only)', table(['Setting', 'Value'], rows)));
}
window.addEventListener('hashchange', () => { const t = (location.hash || '#overview').slice(1); if (TABS.some(x => x[0] === t)) { tab = t; if (D) render(); } });
load(); setInterval(() => { if (document.hidden || document.activeElement && ['INPUT', 'SELECT'].includes(document.activeElement.tagName)) return; load(); }, 20000);
</script></body></html>
"""


def valid_email(e):
    return bool(e) and len(e) <= 120 and " " not in e and e.count("@") == 1 and "." in e.split("@")[-1]


def paddle_verify(raw, header):
    """Paddle-Signature: ts=<unix>;h1=<hex>   signed string = ts + ':' + raw body (HMAC-SHA256)."""
    if not PADDLE_WEBHOOK_SECRET or not header:
        return False
    try:
        parts = [p.split("=", 1) for p in header.split(";") if "=" in p]
        ts = next(v for k, v in parts if k.strip() == "ts")
        sigs = [v.strip() for k, v in parts if k.strip() == "h1"]
        if abs(time.time() - int(ts)) > PADDLE_TOLERANCE:
            return False
    except Exception:
        return False
    want = hmac.new(PADDLE_WEBHOOK_SECRET.encode(), ts.encode() + b":" + raw, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(want, g) for g in sigs)


def _iso_ts(v):
    try:
        return int(datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp())
    except Exception:
        return 0


def paddle_handle(event):
    """Turn a verified Paddle notification into a Premium grant or removal. Returns a short log string."""
    typ = str(event.get("event_type", ""))
    d = event.get("data") or {}
    email = str((d.get("custom_data") or {}).get("dost_email", "")).strip().lower()
    if not valid_email(email):
        return f"{typ}: no Dost email in custom_data, ignored"
    prices = {x for x in (PADDLE_PRICE_MONTH, PADDLE_PRICE_YEAR) if x}
    if prices:
        ids = {str((it.get("price") or {}).get("id", "")) for it in d.get("items", []) if isinstance(it, dict)}
        if ids and not (ids & prices):
            return f"{typ}: not a Dost price, ignored"
    now = int(time.time())
    if typ == "transaction.completed":
        end = _iso_ts((d.get("billing_period") or {}).get("ends_at")) or (now + 31 * 86400)
        premium_set_until(email, max(end, now) + PADDLE_GRACE_DAYS * 86400)
        return f"{typ}: Premium on for {email}"
    if typ in ("subscription.activated", "subscription.updated", "subscription.resumed"):
        if str(d.get("status", "")) in ("active", "trialing", "past_due"):
            end = _iso_ts((d.get("current_billing_period") or {}).get("ends_at"))
            if end:
                premium_set_until(email, max(end, now) + PADDLE_GRACE_DAYS * 86400)
                return f"{typ}: Premium kept for {email}"
        return f"{typ}: nothing to do"
    if typ in ("subscription.canceled", "subscription.paused"):
        premium_remove(email)
        return f"{typ}: Premium removed for {email}"
    return f"{typ}: ignored"


class Handler(BaseHTTPRequestHandler):
    timeout = 120  # drop connections that go quiet while sending a request (big files take a while)

    def log_message(self, fmt, *args):
        pass

    # helpers
    def _json(self, obj, status=200, headers=None):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _session(self):
        return read_session(parse_cookies(self.headers.get("Cookie", "")).get("dost_session", ""))

    def _read_json(self, limit=200_000):
        try:
            length = int(self.headers.get("Content-Length", 0))
            if length > limit:
                return None
            return json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            return None

    # routes
    def do_GET(self):
        if self.path == "/dost-ai-icon.png":
            try:
                body = Path(__file__).with_name("dost-ai-icon.png").read_bytes()
            except OSError as e:
                print(f"[static] Could not read Dost logo: {e}")
                return self.send_error(404, "Logo image unavailable")
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(body)
        elif self.path in ("/", "/index.html"):
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/admin/premium":
            self._admin_premium("GET")
        elif self.path in ("/admin", "/admin/"):
            if plan_of(self._session()) != "owner":
                self.send_response(302)
                self.send_header("Location", "/")
                self.send_header("Content-Length", "0")
                return self.end_headers()
            body = ADMIN_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/admin/stats":
            if plan_of(self._session()) != "owner":
                return self._json({"error": "Only the owner can do this."}, 403)
            self._json(admin_stats())
        elif self.path == "/health":
            self._json({"ok": True, "active": _active, "max": MAX_CONCURRENT})
        elif self.path == "/api/me":
            session = self._session()
            touch_user(session)
            self._json({"user": session, "googleClientId": GOOGLE_CLIENT_ID, "allowGuest": ALLOW_GUEST,
                        "models": model_list(session), "plan": plan_of(session),
                        "upgradeUrl": UPGRADE_URL, "upgradeNote": UPGRADE_NOTE,
                        "price": PREMIUM_PRICE, "period": PREMIUM_PERIOD,
                        "priceYear": PREMIUM_PRICE_YEAR, "upgradeUrlYear": UPGRADE_URL_YEAR,
                        "paddle": ({"token": PADDLE_CLIENT_TOKEN, "env": PADDLE_ENV, "month": PADDLE_PRICE_MONTH, "year": PADDLE_PRICE_YEAR} if PADDLE_ON else None)})
        else:
            self.send_error(404)

    def do_POST(self):
        origin = self.headers.get("Origin")
        if origin and origin not in ALLOWED_ORIGINS:
            return self._json({"error": "Forbidden origin"}, 403)

        if self.path == "/api/login":
            if not GOOGLE_CLIENT_ID:
                return self._json({"error": "Google sign-in is not configured."}, 400)
            data = self._read_json() or {}
            try:
                user = verify_google(str(data.get("credential", "")))
            except Exception as e:
                print(f"[login failed] {e}")
                return self._json({"error": "Google sign-in could not be verified."}, 401)
            if ALLOWED_EMAILS and user["email"].lower() not in ALLOWED_EMAILS:
                print(f"[login blocked] {user['email']} is not in ALLOWED_EMAILS")
                return self._json({"error": "This account is not allowed to use Dost."}, 403)
            cookie = cookie_header(make_session(user), SESSION_DAYS * 86400)
            return self._json({"user": user}, headers={"Set-Cookie": cookie})

        if self.path == "/api/guest":
            if not ALLOW_GUEST:
                return self._json({"error": "Guest access is turned off. Please sign in with Google."}, 403)
            data = self._read_json() or {}
            name = " ".join(str(data.get("name", "")).split())[:30] or "Guest"
            slug = "".join(ch for ch in name.lower() if ch.isalnum())[:30] or "guest"
            user = {"sub": "guest-" + slug, "name": name, "email": "", "picture": ""}
            cookie = cookie_header(make_session(user), SESSION_DAYS * 86400)
            return self._json({"user": user}, headers={"Set-Cookie": cookie})

        if self.path == "/api/logout":
            return self._json({"ok": True}, headers={"Set-Cookie": cookie_header("", 0)})

        if self.path == "/api/admin/premium":
            return self._admin_premium("POST")

        if self.path in ("/api/admin/block", "/api/admin/key", "/api/admin/settings"):
            if plan_of(self._session()) != "owner":
                return self._json({"error": "Only the owner can do this."}, 403)
            data = self._read_json()
            if not isinstance(data, dict):
                return self._json({"error": "Bad request."}, 400)
            if self.path == "/api/admin/block":
                sub = str(data.get("sub", ""))
                me_sub = (self._session() or {}).get("sub")
                if sub == me_sub:
                    return self._json({"error": "You cannot block yourself."}, 400)
                if plan_of({"email": (_users.get(sub) or {}).get("email", ""), "sub": sub}) == "owner":
                    return self._json({"error": "The owner cannot be blocked."}, 400)
                if not set_blocked(sub, data.get("blocked")):
                    return self._json({"error": "Person not found."}, 404)
                return self._json({"ok": True})
            if self.path == "/api/admin/key":
                err = set_saved_key(str(data.get("provider", "")), str(data.get("key") or ""))
                return self._json({"error": err}, 400) if err else self._json({"ok": True})
            err = save_settings(data)
            return self._json({"error": err}, 400) if err else self._json({"ok": True})

        if self.path == "/api/paddle/webhook":
            try:
                length = min(int(self.headers.get("Content-Length", 0)), 1_000_000)
            except ValueError:
                length = 0
            raw = self.rfile.read(length)
            if not paddle_verify(raw, self.headers.get("Paddle-Signature", "")):
                print("[paddle] rejected a notification (bad signature, wrong secret, or clock off by more than 5 minutes)")
                return self._json({"error": "bad signature"}, 400)
            try:
                print("[paddle] " + paddle_handle(json.loads(raw)))
            except Exception as e:
                print(f"[paddle] could not handle notification: {e}")
                return self._json({"error": "failed"}, 500)
            return self._json({"ok": True})

        if self.path == "/chat":
            return self._chat()

        self.send_error(404)

    def _admin_premium(self, method):
        if plan_of(self._session()) != "owner":
            return self._json({"error": "Only the owner can do this."}, 403)
        if method == "GET":
            return self._json({"users": premium_list()})
        data = self._read_json() or {}
        email = str(data.get("email", "")).strip().lower()
        if not email or len(email) > 120 or " " in email or "@" not in email or "." not in email.split("@")[-1]:
            return self._json({"error": "Please enter a valid email address."}, 400)
        if data.get("action") == "revoke":
            premium_remove(email)
        elif data.get("action") == "grant":
            try:
                days = max(0, min(int(data.get("days", 30)), 3650))
            except (TypeError, ValueError):
                days = 30
            premium_set(email, days)
        else:
            return self._json({"error": "bad request"}, 400)
        return self._json({"users": premium_list()})

    def _text(self, status, msg, headers=None):
        body = msg.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _ip(self):
        if TRUST_PROXY:
            forwarded = self.headers.get("X-Forwarded-For", "")
            if forwarded:
                return forwarded.split(",")[-1].strip()  # the address your proxy saw
        return self.client_address[0]

    def _chat(self):
        global _active
        session = self._session()
        if not session:
            return self._json({"error": "Not signed in"}, 401)
        if is_blocked(session["sub"]):
            return self._text(403, "[Error: Your access to Dost has been turned off. Contact the owner if you think this is a mistake.]")
        if client is None:
            return self._text(503, "[Error: No Groq API key is set yet. The owner can add it in the Admin panel, or set GROQ_API_KEY and restart.]")

        try:
            too_big = int(self.headers.get("Content-Length", 0)) > MAX_BODY
        except ValueError:
            too_big = False
        if too_big:
            self.close_connection = True
            return self._text(413, "[Error: That request is too big to send. Remove some files or attach smaller ones.]")
        data = self._read_json(MAX_BODY)
        if not isinstance(data, dict):
            return self._text(400, "[Error: bad request]")
        mode = {"code": "code", "self": "self"}.get(data.get("mode"), "chat")
        if mode == "self" and plan_of(session) != "owner":
            return self._text(403, "[Error: Build mode is only for the owner.]")
        entry = CATALOG.get(str(data.get("model", "auto"))) or CATALOG["auto"]
        limit = ctx_limit_for(entry)
        history, problem = build_history(data.get("messages"), limit, entry["label"])
        if problem:
            return self._text(400, f"[Error: {problem}]")
        plan = plan_of(session)
        if entry["premium"]:
            if entry["provider"] not in paid_clients:
                return self._text(400, f"[Error: {entry['label']} is not set up on this server yet. Pick another model.]")
            if plan == "free":
                return self._text(403, f"[Error: {entry['label']} is a Premium model. Tap \"Unlock premium models\" to get access, or pick a free model.]")

        # fair use: per person, per address, per day
        wait = limiter.allow([(("user", session["sub"]), RATE_PER_MIN, 60), (("ip", self._ip()), IP_RATE_PER_MIN, 60)])
        if wait:
            return self._text(429, f"[Error: You are sending messages too fast. Please wait {wait} seconds and try again.]",
                              {"Retry-After": str(wait)})
        if not limiter.daily_ok(session["sub"]):
            return self._text(429, "[Error: You have reached today's message limit. Please come back tomorrow.]")
        if entry["premium"] and plan != "owner" and not limiter.daily_ok(("paid", session["sub"]), PAID_DAILY_LIMIT):
            return self._text(429, "[Error: You have used today's Premium messages. Pick a free model, or come back tomorrow.]")

        # only so many replies at once; others wait a little, then get a polite "busy" message
        if not slots.acquire(timeout=QUEUE_WAIT):
            return self._text(503, "[Error: Dost is very busy right now. Please try again in a moment.]", {"Retry-After": "10"})
        with _active_lock:
            _active += 1
        problem = None
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()

            def out(text):
                self.wfile.write(text.encode("utf-8"))
                self.wfile.flush()

            problem = stream_reply(history, mode, out, entry)
            if problem:
                out(problem)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass  # browser closed the tab or pressed stop
        except Exception as e:
            import traceback
            traceback.print_exc()  # the full details show in the terminal window
            problem = (f"[Error: Something went wrong inside Dost ({type(e).__name__}: {str(e)[:160]}). "
                       "The full details are in the terminal window where dost_web.py is running.]")
            try:
                self.wfile.write(problem.encode("utf-8"))
                self.wfile.flush()
            except Exception:
                pass
        finally:
            with _active_lock:
                _active -= 1
            slots.release()
            try:
                record_chat(session, entry, plan, problem)
            except Exception as e:
                print(f"[stats] {e}")

def main():
    if _ENV_LOADED:
        print("Settings read from: " + ", ".join(_ENV_LOADED))
    init_keys()
    init_settings()
    init_stats()
    if not API_KEY:
        print("Warning: GROQ_API_KEY is not set. Replies will fail.")
        print('Put GROQ_API_KEY=your-key in the file .env next to dost_web.py (or add it later in the Admin panel).')
    if GOOGLE_CLIENT_ID:
        print("Google sign-in: ON" + (f" (limited to {len(ALLOWED_EMAILS)} email(s))" if ALLOWED_EMAILS else ""))
    else:
        print("Google sign-in: OFF (guest only). Set GOOGLE_CLIENT_ID to turn it on.")
    print("Guest access: " + ("ON" if ALLOW_GUEST else "OFF"))
    print("Models (in order): " + ", ".join(MODELS))
    for prov, spec in _PAID.items():
        print(f"{PROVIDER_NAMES[prov]} models: " + (", ".join(spec["list"]) if prov in paid_clients else f"OFF (set {spec['env']})"))
    print("Owner (all models free): " + (", ".join(sorted(OWNER_EMAILS)) or "NOBODY yet - set OWNER_EMAILS to your Google email"))
    print(f"Premium cap: {PAID_DAILY_LIMIT}/day per person. Payment link: " + (UPGRADE_URL or "not set (UPGRADE_URL)"))
    if PADDLE_ON:
        print(f"Paddle ({PADDLE_ENV}): checkout on. Webhook: " + ("secret set" if PADDLE_WEBHOOK_SECRET else "PADDLE_WEBHOOK_SECRET missing, so Premium will NOT turn on by itself!") + "  URL path: /api/paddle/webhook")
    elif PADDLE_CLIENT_TOKEN or PADDLE_PRICE_MONTH:
        print("Paddle: needs both PADDLE_CLIENT_TOKEN and PADDLE_PRICE_MONTH to switch on.")
    if OPEN_PREMIUM:
        print("WARNING: OPEN_PREMIUM=1, everyone gets Premium models free. Testing only!")
    print("Admin panel: " + (f"{'http://localhost:' + str(PORT)}/admin  (sign in with Google as an owner email)" if OWNER_EMAILS else "needs OWNER_EMAILS"))
    print(f"Limits: {RATE_PER_MIN}/min and {DAILY_LIMIT}/day per person, {IP_RATE_PER_MIN}/min per address, "
          f"{MAX_CONCURRENT} replies at once")
    ThreadingHTTPServer.request_queue_size = 128
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    print(f"{BOT_NAME} is running at http://localhost:{PORT}  (press Ctrl+C to stop)")
    if os.environ.get("OPEN_BROWSER", "1") != "0" and HOST in ("127.0.0.1", "localhost"):
        try:
            import webbrowser
            threading.Timer(0.8, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        flush_stats()


if __name__ == "__main__":
    main()