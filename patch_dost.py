"""
Run this once, in the same folder as dost_web.py:
    .\.venv\Scripts\python.exe patch_dost.py
It saves a backup (dost_web.py.bak), then:
  1. removes Gemini, xAI and OpenAI (code, admin box, model picker text)
  2. adds file attachments (+ button, drag and drop)
  3. turns long pasted text into a "PASTED" card with an edit pencil
  4. raises the message size limits so code files fit
"""
import re
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
if "/* ---------- attachments: pasted text + code files ---------- */" in src:
    print("Attachments patch is already present; no changes made.")
    raise SystemExit(0)

shutil.copy(p, p.with_name("dost_web.py.bak"))
miss = []


def rep(old, new, name):
    global src
    if old not in src:
        miss.append(name)
        return
    src = src.replace(old, new)


# ---------------------------------------------------------------- 1. remove Gemini / xAI / OpenAI
rep('PROVIDER_ORDER = ["groq", "anthropic", "openai"]', 'PROVIDER_ORDER = ["groq", "anthropic"]', "provider order")
rep('''    _key = os.environ.get(_spec["env"], "").strip() or (os.environ.get("GOOGLE_API_KEY", "").strip() if _prov == "gemini" else "")''',
    '''    _key = os.environ.get(_spec["env"], "").strip()''', "key lookup")
rep('''    else:
        _extra = {"base_url": _spec["base"]} if _spec["base"] else {}
        paid_clients[_prov] = OpenAI(api_key=_key, timeout=120.0, max_retries=0, **_extra)
''', "", "openai client (startup)")
rep('''        if _prov == "anthropic":
            _label, _note = _claude_label(_m), next((n for k, n in _CLAUDE_NOTES.items() if k in _m), "premium")
        else:
            _label, _note = _LABELS.get(_m, (_m, "premium"))
''', '''        _label, _note = _claude_label(_m), next((n for k, n in _CLAUDE_NOTES.items() if k in _m), "premium")
''', "catalog labels")
src = re.sub(r"def stream_paid\(.*?(?=def stream_reply\()", "", src, flags=re.S)
rep('''    if entry.get("premium"):
        return stream_paid(entry, history, mode, out)
''', "", "stream_paid call")
rep('''or (os.environ.get("GOOGLE_API_KEY", "").strip() if prov == "gemini" else "")''', "", "env_key google")
rep('''    else:
        extra = {"base_url": spec["base"]} if spec["base"] else {}
        paid_clients[prov] = OpenAI(api_key=key, timeout=120.0, max_retries=0, **extra)
''', "", "openai client (admin)")
rep("'Claude, GPT, Gemini and Grok models'", "'Claude models'", "upgrade text")
rep("To change which model names are used, set the OPENAI_MODELS, GEMINI_MODELS, XAI_MODELS or CLAUDE_MODELS variables and restart.",
    "To change which Claude model names are used, set CLAUDE_MODELS and restart.", "admin text")
rep("$env:ANTHROPIC_API_KEY  $env:OPENAI_API_KEY  $env:GEMINI_API_KEY  $env:XAI_API_KEY", "$env:ANTHROPIC_API_KEY", "docstring keys")
rep("Override model lists with CLAUDE_MODELS, OPENAI_MODELS, GEMINI_MODELS, XAI_MODELS.", "Override the Claude model list with CLAUDE_MODELS.", "docstring models")
rep("models (Claude, OpenAI, Google Gemini, xAI Grok) for the providers whose key you set:", "models (Claude) for the provider whose key you set:", "docstring list")

# ---------------------------------------------------------------- 4. bigger limits
rep('_env_int("MAX_MSG_CHARS", 12000)', '_env_int("MAX_MSG_CHARS", 60000)', "max msg")
rep('_env_int("MAX_CONTEXT_CHARS", 24000)', '_env_int("MAX_CONTEXT_CHARS", 120000)', "max context")
rep('''length = min(int(self.headers.get("Content-Length", 0)), 1_000_000)
            return json.loads''', '''length = min(int(self.headers.get("Content-Length", 0)), 4_000_000)
            return json.loads''', "body size")

# ---------------------------------------------------------------- 2 + 3. attachments and PASTED cards
rep('<form id="form" class="composer" autocomplete="off">',
    '<form id="form" class="composer" autocomplete="off">\n      <div id="tray" class="tray" hidden></div>', "tray html")
rep('<button id="plusBtn" class="ibtn" type="button" title="New chat" aria-label="New chat">',
    '<button id="plusBtn" class="ibtn" type="button" title="Attach files" aria-label="Attach files">', "plus button")

CSS = r'''
.tray{max-width:790px;margin:0 auto 8px;display:flex;gap:10px;flex-wrap:wrap}
.achips{display:flex;gap:8px;flex-wrap:wrap;justify-content:flex-end}
.achip{position:relative;width:150px;padding:10px 11px;border-radius:14px;background:var(--panel);border:1px solid var(--border);text-align:left;color:var(--text)}
.aprev{font-size:12px;line-height:1.35;color:var(--muted);height:64px;overflow:hidden;word-break:break-word;white-space:pre-wrap}
.afoot{display:flex;align-items:center;gap:6px;margin-top:8px}
.atag{font-size:10.5px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;padding:3px 8px;border-radius:7px;background:var(--panel2);border:1px solid var(--border);flex:none}
.aname{font-size:11.5px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0;flex:1}
.aedit{margin-left:auto;width:28px;height:28px;border-radius:8px;display:grid;place-items:center;background:var(--panel2);color:var(--muted);flex:none}
.aedit:hover{color:var(--text)}
.adel{position:absolute;top:-7px;right:-7px;width:22px;height:22px;border-radius:50%;background:var(--text);color:var(--bg);font-size:15px;line-height:1;display:grid;place-items:center}
.uwrap{display:flex;flex-direction:column;align-items:flex-end;gap:8px;max-width:82%}
.uwrap .bubble{max-width:100%}
.adlg{width:100%;min-height:260px;max-height:60vh;resize:vertical;padding:12px;border-radius:12px;border:1px solid var(--border);background:var(--bg);color:var(--text);font:13px/1.5 Consolas,Menlo,monospace}
.drop{outline:2px dashed var(--accent);outline-offset:-6px}
'''
rep(".dlg-dummy{margin:0;box-shadow:var(--shadow)}", ".dlg-dummy{margin:0;box-shadow:var(--shadow)}" + CSS, "css")

JS = r'''/* ---------- attachments: pasted text + code files ---------- */
let atts = [];
const MAX_ATT_CHARS = 50000, MAX_ATTS = 6;
const ICON_EDIT = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z"/></svg>';
const fullText = m => {
  let t = m.content || ((m.att && m.att.length) ? 'See the attached content below.' : '');
  (m.att || []).forEach(a => { t += '\n\n--- ' + (a.kind === 'paste' ? 'Pasted text' : 'File: ' + a.name) + ' ---\n' + a.text + '\n--- end ---'; });
  return t;
};
function chipEl(a, onEdit, onDel) {
  const c = el('div', 'achip');
  c.appendChild(el('div', 'aprev', a.text.slice(0, 160)));
  const f = el('div', 'afoot');
  f.appendChild(el('span', 'atag', a.kind === 'paste' ? 'Pasted' : ((a.name.split('.').pop() || 'file').slice(0, 6))));
  if (a.kind === 'file') f.appendChild(el('span', 'aname', a.name));
  if (onEdit) { const b = el('button', 'aedit'); b.type = 'button'; b.title = 'Edit'; b.innerHTML = ICON_EDIT; b.addEventListener('click', onEdit); f.appendChild(b); }
  c.appendChild(f);
  if (onDel) { const x = el('button', 'adel', '\u00d7'); x.type = 'button'; x.title = 'Remove'; x.addEventListener('click', onDel); c.appendChild(x); }
  return c;
}
function renderTray() {
  const t = $('#tray'); t.innerHTML = ''; t.hidden = !atts.length;
  atts.forEach(a => t.appendChild(chipEl(a, () => editAtt(a), () => { atts.splice(atts.indexOf(a), 1); renderTray(); updateSend(); })));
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
  if (total > MAX_ATT_CHARS) return toast('That is too much text for one message. Try a smaller file or just the part you need.');
  atts.push(a); renderTray(); updateSend();
}
async function addFiles(files) {
  for (const f of files) {
    if (f.size > 400000) { toast(f.name + ' is too big (max 400 KB).'); continue; }
    let text = ''; try { text = await f.text(); } catch (e) { toast('Could not read ' + f.name + '.'); continue; }
    if (text.indexOf('\0') !== -1) { toast(f.name + ' is not a text or code file.'); continue; }
    if (!text.trim()) { toast(f.name + ' is empty.'); continue; }
    addAtt({ kind: 'file', name: f.name, text });
  }
}
const picker = document.createElement('input');
picker.type = 'file'; picker.multiple = true; picker.hidden = true;
picker.accept = '.py,.js,.ts,.tsx,.jsx,.html,.css,.json,.md,.txt,.php,.java,.c,.h,.cpp,.cs,.go,.rs,.rb,.sql,.sh,.ps1,.yml,.yaml,.xml,.csv,.ini,.toml,.vue,.env,text/*';
document.body.appendChild(picker);
picker.addEventListener('change', async () => { await addFiles([...picker.files]); picker.value = ''; });
input.addEventListener('paste', e => {
  const t = ((e.clipboardData || window.clipboardData).getData('text')) || '';
  if (t.length > 1500 || t.split('\n').length > 20) { e.preventDefault(); addAtt({ kind: 'paste', name: 'Pasted text', text: t }); }
});
['dragenter', 'dragover'].forEach(ev => form.addEventListener(ev, e => { if (e.dataTransfer && [...e.dataTransfer.types].includes('Files')) { e.preventDefault(); form.classList.add('drop'); } }));
['dragleave', 'drop'].forEach(ev => form.addEventListener(ev, () => form.classList.remove('drop')));
form.addEventListener('drop', e => { if (e.dataTransfer && e.dataTransfer.files.length) { e.preventDefault(); addFiles([...e.dataTransfer.files]); } });

/* ---------- start ---------- */'''
rep("/* ---------- start ---------- */", JS, "js block")
rep("$('#plusBtn').addEventListener('click', () => { if (!busy) $('#newChat').click(); input.focus(); });",
    "$('#plusBtn').addEventListener('click', () => { if (!busy) picker.click(); });", "plus click")
rep("function updateSend() { sendBtn.disabled = !busy && !input.value.trim(); }",
    "function updateSend() { sendBtn.disabled = !busy && !input.value.trim() && !atts.length; }", "updateSend")
rep("function makeRow(role, content) {", "function makeRow(role, content, att) {", "makeRow sig")
rep("  row.appendChild(bubble); row._bubble = bubble; return row;",
    """  if (role === 'user' && att && att.length) {
    const w = el('div', 'uwrap'), cs = el('div', 'achips');
    att.forEach(a => cs.appendChild(chipEl(a)));
    w.appendChild(cs); if (content) w.appendChild(bubble); row.appendChild(w);
  } else row.appendChild(bubble);
  row._bubble = bubble; return row;""", "makeRow body")
rep("inner.appendChild(makeRow(m.role, m.content)));", "inner.appendChild(makeRow(m.role, m.content, m.att)));", "render msgs")
rep("async function send(text) {\n  const chat = activeChat();",
    "async function send(text, atts0) {\n  atts0 = atts0 || [];\n  const label = text || (atts0[0] && atts0[0].name) || 'Attachment';\n  const chat = activeChat();", "send start")
rep("chat.messages.push({ role: 'user', content: text });", "chat.messages.push({ role: 'user', content: text, att: atts0 });", "push msg")
rep("chat.title = text.length > 40 ? text.slice(0, 40)", "chat.title = label.length > 40 ? label.slice(0, 40)", "title a")
rep(r"'\u2026' : text;", r"'\u2026' : label;", "title b")
rep("const userRow = makeRow('user', text);", "const userRow = makeRow('user', text, atts0);", "user row")
rep("messages: chat.messages.slice(-40), mode:", "messages: chat.messages.slice(-40).map(m => ({ role: m.role, content: fullText(m) })), mode:", "request body")
rep("input.value = text; grow(); updateSend();", "input.value = text; atts.push(...atts0); renderTray(); grow(); updateSend();", "restore")
rep("""  const text = input.value.trim();
  if (!text) return;
  input.value = ''; grow(); updateSend(); send(text);""",
    """  const text = input.value.trim();
  if (!text && !atts.length) return;
  const a = atts.splice(0); renderTray();
  input.value = ''; grow(); updateSend(); send(text, a);""", "submit")

p.write_text(src, encoding="utf-8")
if miss:
    print("Done, but these parts were not found (already changed?):", ", ".join(miss))
else:
    print("Done. Everything was applied. Backup saved as dost_web.py.bak")
print("Now restart dost_web.py.")