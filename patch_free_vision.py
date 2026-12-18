"""
Separate patch: free models can read images too.
  - Messages with images go to vision models on Groq (set with VISION_MODELS)
  - Text-only messages keep using the normal free models
  - The "Only Claude models can read images" block is removed

Run in the same folder as dost_web.py:
    .\\.venv\\Scripts\\python.exe patch_free_vision.py

Backup is saved as dost_web.py.bak6. Safe to run twice.
Works whether or not patch_images.py was applied first.
"""
import re
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
if "VISION_MODELS = [" in src:
    print("Already applied; no changes made.")
    raise SystemExit(0)

NEW_STREAM = r'''VISION_MODELS = [m.strip() for m in os.environ.get(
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


'''

a = src.find("def stream_reply(")
b = src.find("# ---------------------------------------------------------------- sessions")
if src.count("def stream_reply(") != 1 or a == -1 or b <= a:
    raise SystemExit("Could not find stream_reply() exactly once. Send me dost_web.py and I will adjust the patch.")
src = src[:a] + NEW_STREAM + src[b:]

# remove the Claude-only image block (only present if patch_images.py was applied)
GUARD = ('        if any(m.get("images") for m in history) and entry["provider"] != "anthropic":\n'
         '            return self._text(400, "[Error: Only Claude models can read images. Pick a Claude model from the picker, or remove the image.]")\n')
src = src.replace(GUARD, "")

# remove the client-side "Images need a Claude model" hint (only present if patch_images.py was applied)
HINT = ("    if (!($('#modelSel').value || '').startsWith('claude-')) "
        "toast('Images need a Claude model. Pick one from the model picker before sending.');\n")
src = src.replace(HINT, "")

shutil.copy(p, p.with_name("dost_web.py.bak6"))
p.write_text(src, encoding="utf-8")
print("Done. Images now go to the free vision models (VISION_MODELS).")
print("Backup saved as dost_web.py.bak6. Restart dost_web.py and refresh with Ctrl+F5.")
print("If a vision model name stops working, update VISION_MODELS in dost.env (check console.groq.com for current names).")
