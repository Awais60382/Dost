"""
Run AFTER patch_dost.py, in the same folder as dost_web.py:
    .\\.venv\\Scripts\\python.exe patch_dost_files.py

Adds:
  1. A Download button on every code block. If the reply names the file
     (```html index.html), the download keeps that name.
  2. Images: the model writes SVG in an ```svg block. Dost shows a preview
     and a Download button.
  3. Prompt rules that tell the model to name files and use SVG for images.
  4. Nicer styling for code blocks, previews and attachment cards.

It saves a backup as dost_web.py.bak2 first and is safe to run twice.
"""
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
MARK = "/* ---------- files: downloads + svg previews ---------- */"
if MARK in src:
    print("This patch is already applied; no changes made.")
    raise SystemExit(0)

shutil.copy(p, p.with_name("dost_web.py.bak2"))
miss = []


def rep(old, new, name):
    global src
    if src.count(old) != 1:
        miss.append(name)
        return
    src = src.replace(old, new)


# 1. fenced blocks may name their file: ```html index.html
rep(r'''  src = src.replace(/```([\w+#.-]*)[ \t]*\n?([\s\S]*?)(```|$)/g, (m, lang, code) => {
    blocks.push({ lang, code: code.replace(/\n+$/, '') });''',
    r'''  src = src.replace(/```([\w+#.-]*)(?:[ \t]+([\w.\-]+))?[ \t]*\n?([\s\S]*?)(```|$)/g, (m, lang, name, code) => {
    blocks.push({ lang, name: name || '', code: code.replace(/\n+$/, '') });''',
    "fence regex")

# 2. new code block renderer (Download button + SVG preview)
NEW_CODEBLOCK = r'''/* ---------- files: downloads + svg previews ---------- */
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
'''
a = src.find("function codeBlock(b) {")
z = src.find("function renderMarkdown(src) {")
if a != -1 and z > a:
    src = src[:a] + NEW_CODEBLOCK + src[z:]
else:
    miss.append("codeBlock function")

# 3. download click handler
rep("$('#messages').addEventListener('click', e => {",
    r"""$('#messages').addEventListener('click', e => {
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
  }""", "download handler")

# 4. prompt rules
rep("- Use Markdown (short lists, **bold**, fenced code blocks) when it helps readability.",
    "- Use Markdown (short lists, **bold**, fenced code blocks) when it helps readability.\n"
    "- When the user asks for a file, put its full contents in one fenced block whose info string is the language, then the filename, e.g. ```html index.html. "
    "For an image, logo or illustration, write it as SVG in an ```svg block; Dost shows it and offers a download.",
    "chat prompt")
rep("- Use fenced code blocks with the language name for code.",
    "- Use fenced code blocks with the language name for code. When a file is requested, use the info string \"language filename\" "
    "(e.g. ```python app.py) so the user can download it. Images are SVG in an ```svg block.",
    "code prompt")

# 5. styling
CSS = r"""/* files: downloads + svg previews */
.cbtns{display:flex;gap:6px}
.dl{font-size:12px;color:#c3c9d8;padding:3px 10px;border-radius:7px;border:1px solid rgba(255,255,255,.12)}
.dl:hover{background:rgba(255,255,255,.1)}
.svgprev{margin:.4em 0 .6em;padding:18px;border-radius:14px;background:var(--panel2);border:1px solid var(--border);display:flex;justify-content:center}
.svgprev img{max-width:100%;max-height:380px;height:auto}
.achip{transition:border-color .15s,transform .15s}
.achip:hover{border-color:rgba(124,92,255,.55);transform:translateY(-1px)}
.atag{color:var(--accent)}
"""
rep("@media(prefers-reduced-motion:reduce)", CSS + "@media(prefers-reduced-motion:reduce)", "css")

p.write_text(src, encoding="utf-8")
if miss:
    print("Done, but these parts were not found (check the file version):", ", ".join(miss))
else:
    print("Done. Backup saved as dost_web.py.bak2")
print("Restart dost_web.py and refresh the browser with Ctrl+F5.")
