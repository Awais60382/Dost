"""
Makes Dost work with API keys from other AI companies, not just Groq and Anthropic:
OpenAI, Google Gemini, xAI Grok, DeepSeek, Mistral, OpenRouter, and any OpenAI-compatible
service (Together, Fireworks, Ollama, LM Studio, ...) through the "custom" provider.

Usage (PowerShell, in the folder that has dost_web.py):
    python add_providers_patch.py
    python add_providers_patch.py "C:\\path\\to\\dost_web.py"

A backup is saved as dost_web.py.providers.bak first. Running it twice is safe.
Nothing needs installing: these providers use the 'openai' package you already have.
"""
import shutil
import sys
from pathlib import Path

target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("dost_web.py")
if not target.exists():
    sys.exit(f"Could not find {target}. Put this script next to dost_web.py or pass the path.")

text = target.read_text(encoding="utf-8")
if "def stream_compat(" in text:
    sys.exit("dost_web.py already has the multi-provider patch. Nothing to do.")


def rep(src, old, new, label):
    n = src.count(old)
    if n != 1:
        sys.exit(f"Patch step '{label}' failed: expected 1 match, found {n}. "
                 "Your dost_web.py differs from the version I patched. Nothing was changed.")
    return src.replace(old, new)


# ------------------------------------------------- 1. the list of providers
text = rep(text, r'''PROVIDER_NAMES = {"anthropic": "Anthropic"}
_PAID = {
    "anthropic": {"group": "Claude (premium)", "env": "ANTHROPIC_API_KEY", "var": "CLAUDE_MODELS",
                  "models": "claude-haiku-5-5,claude-sonnet-5-5,claude-opus-5-5", "base": None},
}''', r'''PROVIDER_NAMES = {"anthropic": "Anthropic", "openai": "OpenAI", "google": "Google Gemini", "xai": "xAI Grok",
                  "deepseek": "DeepSeek", "mistral": "Mistral", "openrouter": "OpenRouter", "custom": "Custom (OpenAI-compatible)"}
# Every provider except Anthropic is reached through the OpenAI-compatible API, so the 'openai' package is enough.
# Change the model names with the variable in "var" (comma separated), e.g.  OPENAI_MODELS=gpt-5,gpt-5-mini
_PAID = {
    "anthropic": {"group": "Claude (premium)", "env": "ANTHROPIC_API_KEY", "var": "CLAUDE_MODELS",
                  "models": "claude-haiku-5-5,claude-sonnet-5-5,claude-opus-5-5", "base": None},
    "openai": {"group": "OpenAI (premium)", "env": "OPENAI_API_KEY", "var": "OPENAI_MODELS",
               "models": "gpt-4o-mini,gpt-4o", "base": "https://api.openai.com/v1"},
    "google": {"group": "Gemini (premium)", "env": "GEMINI_API_KEY", "var": "GEMINI_MODELS",
               "models": "gemini-2.5-flash,gemini-2.5-pro", "base": "https://generativelanguage.googleapis.com/v1beta/openai/"},
    "xai": {"group": "Grok (premium)", "env": "XAI_API_KEY", "var": "GROK_MODELS",
            "models": "grok-3-mini,grok-3", "base": "https://api.x.ai/v1"},
    "deepseek": {"group": "DeepSeek (premium)", "env": "DEEPSEEK_API_KEY", "var": "DEEPSEEK_MODELS",
                 "models": "deepseek-chat,deepseek-reasoner", "base": "https://api.deepseek.com"},
    "mistral": {"group": "Mistral (premium)", "env": "MISTRAL_API_KEY", "var": "MISTRAL_MODELS",
                "models": "mistral-small-latest,mistral-large-latest", "base": "https://api.mistral.ai/v1"},
    "openrouter": {"group": "OpenRouter (premium)", "env": "OPENROUTER_API_KEY", "var": "OPENROUTER_MODELS",
                   "models": "openai/gpt-4o-mini,google/gemini-2.5-flash", "base": "https://openrouter.ai/api/v1"},
    "custom": {"group": "Custom (premium)", "env": "CUSTOM_API_KEY", "var": "CUSTOM_MODELS",
               "models": "", "base": os.environ.get("CUSTOM_BASE_URL", "").strip() or None},
}''', "provider list")

# ------------------------------------------------- 2. create clients at start-up
text = rep(text, r'''        except ImportError:
            print("Claude models need one more package. Run:  python -m pip install anthropic")
claude = paid_clients.get("anthropic")''', r'''        except ImportError:
            print("Claude models need one more package. Run:  python -m pip install anthropic")
    elif _spec["base"]:
        paid_clients[_prov] = OpenAI(api_key=_key, base_url=_spec["base"], timeout=300.0, max_retries=0)
claude = paid_clients.get("anthropic")''', "startup clients")

# ------------------------------------------------- 3. labels in the model picker
text = rep(text, 'CATALOG = {"auto": {"id": "auto"',
           'def _plain_label(model_id):\n    return model_id.split("/")[-1]\n\n\nCATALOG = {"auto": {"id": "auto"', "plain label")

text = rep(text,
    '''        _label, _note = _claude_label(_m), next((n for k, n in _CLAUDE_NOTES.items() if k in _m), "premium")''',
    '''        if _prov == "anthropic":
            _label, _note = _claude_label(_m), next((n for k, n in _CLAUDE_NOTES.items() if k in _m), "premium")
        else:
            _label, _note = _plain_label(_m), "premium"''', "catalog labels")

text = rep(text, r'''            if e["provider"] not in paid_clients:
                if plan != "owner":
                    continue  # visitors never see providers you have not set up
                item["available"], item["note"] = False, f"needs {PROVIDER_NAMES[e['provider']]} key"''',
           r'''            if e["provider"] not in paid_clients:
                continue  # providers without a key stay hidden (add keys in the Admin panel)''', "model_list")

# ------------------------------------------------- 4. context size for non-Groq models
text = rep(text,
    'return min(CLAUDE_CONTEXT_CHARS if entry["provider"] == "anthropic" else GROQ_CONTEXT_CHARS, MAX_MSG_CHARS * 2)',
    'return min(GROQ_CONTEXT_CHARS if entry["provider"] == "groq" else CLAUDE_CONTEXT_CHARS, MAX_MSG_CHARS * 2)',
    "context limit")

# ------------------------------------------------- 5. the streaming function for the new providers
STREAM = r'''def stream_compat(entry, history, mode, out):
    """Stream a reply from a paid OpenAI-compatible provider (OpenAI, Gemini, Grok, DeepSeek, ...).
    No silent fallback: these models cost money, so errors are shown to the user."""
    cl = paid_clients.get(entry["provider"])
    pname = PROVIDER_NAMES.get(entry["provider"], entry["provider"])
    if cl is None:
        return f"[Error: {entry['label']} is not set up on this server yet. Pick another model.]"
    cfg = MODE_SETTINGS[mode]
    messages = _openai_messages(history, mode)
    # Some models (newer OpenAI ones) refuse max_tokens or temperature: try the next form of the request.
    variants = (dict(max_tokens=cfg["max_tokens"], temperature=cfg["temperature"]),
                dict(max_tokens=cfg["max_tokens"]),
                dict(max_completion_tokens=cfg["max_tokens"]))
    last = None
    for extra in variants:
        sent = False
        cut = False
        try:
            for chunk in cl.chat.completions.create(model=entry["model"], messages=messages, stream=True, **extra):
                if chunk.choices:
                    ch = chunk.choices[0]
                    text = getattr(ch.delta, "content", None) or ""
                    if getattr(ch, "finish_reason", None) == "length":
                        cut = True
                    if text:
                        sent = True
                        out(text)
            if not sent:
                print(f"[{entry['model']}] empty: model returned no text")
                return f"[Error: {entry['label']} returned an empty reply. Please try again or choose another model.]"
            if cut:
                out(LENGTH_NOTE)
            return None
        except OpenAIError as e:
            if sent:
                out("\n\n_(The reply was cut off. Please try again.)_")
                return None
            kind, _ = classify(e)
            print(f"[{entry['model']}] {kind}: {str(e)[:200]}")
            low = str(e).lower()
            if kind == "bad":
                last = e
                continue  # try the next form of the request
            if kind == "toolarge":
                return f"[Error: That is more than {entry['label']} can read at once. Send the file in parts or attach only the part you need.]"
            if any(t in low for t in ("credit", "quota", "billing", "insufficient")):
                return f"[Error: The {pname} account is out of credit or over its quota. Add credit with {pname}, or pick another model.]"
            return {
                "auth": f"[Error: The {pname} API key was rejected. Update it in the Admin panel (Models & keys).]",
                "busy": f"[Error: {entry['label']} is busy right now. Try again in a minute, or switch to Dost Auto.]",
                "missing": f"[Error: Your {pname} account cannot use {entry['label']}. Check the model name (see the *_MODELS setting for this provider).]",
            }.get(kind, f"[Error: {entry['label']} failed: {str(e)[:200]}]")
    return f"[Error: {entry['label']} rejected the request: {str(last)[:200]}]"


VISION_MODELS = ['''
text = rep(text, "VISION_MODELS = [", STREAM, "stream_compat")

text = rep(text, "        return stream_claude(entry, history, mode, out)\n",
           "        return stream_claude(entry, history, mode, out)\n"
           '    if entry["provider"] != "groq":\n'
           "        return stream_compat(entry, history, mode, out)\n", "stream_reply hook")

# ------------------------------------------------- 6. admin panel: saving keys for every provider
text = rep(text, 'PROVIDER_ORDER = ["groq", "anthropic"]', 'PROVIDER_ORDER = ["groq"] + list(_PAID)', "provider order")

text = rep(text, r'''        CLAUDE_ERRORS = (anthropic.APIError,)
    claude = paid_clients.get("anthropic")
    return ""''', r'''        CLAUDE_ERRORS = (anthropic.APIError,)
    elif spec["base"]:
        paid_clients[prov] = OpenAI(api_key=key, base_url=spec["base"], timeout=300.0, max_retries=0)
    else:
        return "This provider needs its address first: set CUSTOM_BASE_URL (for example https://api.together.xyz/v1) and restart."
    claude = paid_clients.get("anthropic")
    return ""''', "admin build provider")

text = rep(text, "To change which Claude model names are used, set CLAUDE_MODELS and restart.",
           "To change model names, set CLAUDE_MODELS, OPENAI_MODELS, GEMINI_MODELS, GROK_MODELS, DEEPSEEK_MODELS, MISTRAL_MODELS, OPENROUTER_MODELS or CUSTOM_MODELS (comma separated) and restart.",
           "admin hint")

# ------------------------------------------------- 7. wording in the upgrade window
text = rep(text, "'Claude models' + (locked.length", "'Premium models' + (locked.length", "upgrade wording")

backup = target.with_name(target.name + ".providers.bak")
shutil.copy2(target, backup)
target.write_text(text, encoding="utf-8", newline="")
print(f"Done. Patched {target.name}. Backup saved as {backup.name}.")
print("Restart dost_web.py. Then add keys in Admin panel > Models & keys (no restart needed for keys).")