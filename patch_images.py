"""
Separate patch: image support.
  - Attach images with the + menu, drag and drop, or paste (screenshots too)
  - Images are resized in the browser, shown as thumbnails
  - Claude models (Premium) read the images; free models show a clear message

Run in the same folder as dost_web.py:
    .\\.venv\\Scripts\\python.exe patch_images.py

Backup is saved as dost_web.py.bak5. The file is only written if every part matches.
Safe to run twice.
"""
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
MARK = "/* ---------- images ---------- */"
if MARK in src:
    print("Already applied; no changes made.")
    raise SystemExit(0)

misses = []


def rep(old, new, name):
    global src
    if src.count(old) != 1:
        misses.append(name)
        return
    src = src.replace(old, new)


# ------------------------------------------------------------------ server (Python)
NEW_PY_BUILD = r'''ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}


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


'''
a = src.find("def build_history(")
b = src.find("def _prompt_for(mode):")
if src.count("def build_history(") != 1 or a == -1 or b <= a:
    misses.append("build_history block")
else:
    src = src[:a] + NEW_PY_BUILD + src[b:]

rep("system=_prompt_for(mode), messages=history)",
    "system=_prompt_for(mode), messages=_claude_messages(history))", "claude messages")
rep('    messages = [{"role": "system", "content": _prompt_for(mode)}] + history',
    '    messages = [{"role": "system", "content": _prompt_for(mode)}] + [{"role": m["role"], "content": m["content"]} for m in history]',
    "groq messages (strip images key)")
rep('        plan = plan_of(session)\n        if entry["premium"]:',
    '        if any(m.get("images") for m in history) and entry["provider"] != "anthropic":\n'
    '            return self._text(400, "[Error: Only Claude models can read images. Pick a Claude model from the picker, or remove the image.]")\n'
    '        plan = plan_of(session)\n        if entry["premium"]:',
    "image guard")

# ------------------------------------------------------------------ browser (JavaScript + CSS)
IMG_JS = r'''/* ---------- images ---------- */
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
    if (!($('#modelSel').value || '').startsWith('claude-')) toast('Images need a Claude model. Pick one from the model picker before sending.');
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
'''

rep("picker.accept = '", "picker.accept = 'image/*,", "picker accept")
rep("async function addFiles(files) {\n  for (const f of files) {\n",
    IMG_JS + "async function addFiles(files) {\n  for (const f of files) {\n"
    "    if (f.type && f.type.startsWith('image/')) { await addImage(f); continue; }\n",
    "addFiles image branch")
rep("function chipEl(a, onEdit, onDel) {\n",
    "function chipEl(a, onEdit, onDel) {\n  if (a.kind === 'image') return imgChip(a, onDel);\n",
    "chipEl image")
rep("(m.att || []).forEach(a => { t += ",
    "(m.att || []).forEach(a => { if (a.kind === 'image') return; t += ",
    "fullText skip images")
rep("input.addEventListener('paste', e => {\n",
    "input.addEventListener('paste', e => {\n"
    "  const pics = [...((e.clipboardData && e.clipboardData.items) || [])].filter(i => i.kind === 'file' && i.type.startsWith('image/')).map(i => i.getAsFile()).filter(Boolean);\n"
    "  if (pics.length) { e.preventDefault(); addFiles(pics); return; }\n",
    "paste images")
rep("messages: chat.messages.slice(-40).map(m => ({ role: m.role, content: fullText(m) })), mode:",
    "messages: chat.messages.slice(-40).map((m, i, arr) => ({ role: m.role, content: fullText(m), images: (i === arr.length - 1 && m.role === 'user') ? imagesOf(m) : [] })), mode:",
    "send images")
rep("const cut = n => function (k, v) {\n    return (n != null && k === 'text'",
    "const cut = n => function (k, v) {\n"
    "    if (n != null && this.kind === 'image' && (k === 'data' || k === 'url')) return undefined;\n"
    "    return (n != null && k === 'text'",
    "save: drop image data when storage is tight")

CSS = r'''/* images */
.imgchip{width:auto;min-width:0;max-width:260px;padding:6px 14px 6px 6px}
.ithumb{width:56px;height:56px;object-fit:cover;border-radius:11px;flex:none;background:var(--panel2)}
'''
rep("@media(prefers-reduced-motion:reduce)", CSS + "@media(prefers-reduced-motion:reduce)", "css")

if misses:
    raise SystemExit("These parts did not match your file, so nothing was changed: " + ", ".join(misses)
                     + ". Send me dost_web.py and I will adjust the patch.")

shutil.copy(p, p.with_name("dost_web.py.bak5"))
p.write_text(src, encoding="utf-8")
print("Done. Images can now be attached, pasted and dropped.")
print("Images are read by Claude models only. Free models show a message asking to switch.")
print("Backup saved as dost_web.py.bak5. Restart dost_web.py and refresh with Ctrl+F5.")
