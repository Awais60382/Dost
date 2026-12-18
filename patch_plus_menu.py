"""
Separate patch: the + button opens a menu (Upload files, Paste from clipboard,
Chat / Code / Build modes with a checkmark on the current one).

Run in the same folder as dost_web.py:
    .\\.venv\\Scripts\\python.exe patch_plus_menu.py

Backup is saved as dost_web.py.bak4. Safe to run twice.
"""
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
MARK = "/* ---------- + menu (upload, paste, mode) ---------- */"
if MARK in src:
    print("Already applied; no changes made.")
    raise SystemExit(0)

OLD_CLICK = "$('#plusBtn').addEventListener('click', () => { if (!busy) picker.click(); });"
CSS_ANCHOR = "@media(prefers-reduced-motion:reduce)"

NEW_JS = r'''/* ---------- + menu (upload, paste, mode) ---------- */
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
'''

CSS = r'''/* + menu */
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
'''

if src.count(OLD_CLICK) != 1:
    raise SystemExit("Could not find the + button click line exactly once. Send me dost_web.py and I will adjust the patch.")
if src.count(CSS_ANCHOR) != 1:
    raise SystemExit("Could not find the CSS insertion point. Send me dost_web.py and I will adjust the patch.")

shutil.copy(p, p.with_name("dost_web.py.bak4"))
src = src.replace(OLD_CLICK, NEW_JS)
src = src.replace(CSS_ANCHOR, CSS + CSS_ANCHOR)
p.write_text(src, encoding="utf-8")
print("Done. The + button now opens the menu.")
print("Backup saved as dost_web.py.bak4. Restart dost_web.py and refresh with Ctrl+F5.")
