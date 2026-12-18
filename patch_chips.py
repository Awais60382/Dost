"""
Run once in the same folder as dost_web.py (after patch_dost.py):
    .\.venv\Scripts\python.exe patch_chips.py
Attached files now show as a card with the file name and a small extension tag (like PY).
Pasted text keeps its preview, the PASTED tag and the pencil.
"""
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
shutil.copy(p, p.with_name("dost_web.py.bak2"))
miss = []


def rep(old, new, name):
    global src
    if old not in src:
        miss.append(name)
        return
    src = src.replace(old, new, 1)


rep("const c = el('div', 'achip');", "const c = el('div', 'achip' + (a.kind === 'file' ? ' file' : ''));", "card class")
rep("c.appendChild(el('div', 'aprev', a.text.slice(0, 160)));",
    "c.appendChild(el('div', 'aprev', a.kind === 'file' ? a.name : a.text.slice(0, 160)));", "card text")
rep("  if (a.kind === 'file') f.appendChild(el('span', 'aname', a.name));\n", "", "old name label")
rep("chipEl(a, () => editAtt(a), () =>", "chipEl(a, a.kind === 'paste' ? () => editAtt(a) : null, () =>", "pencil only on pasted text")
rep(".drop{outline:2px dashed var(--accent);outline-offset:-6px}",
    ".drop{outline:2px dashed var(--accent);outline-offset:-6px}\n"
    ".achip.file{min-height:112px;border-radius:16px}\n"
    ".achip.file .aprev{color:var(--text);font-size:14.5px;font-weight:500;line-height:1.35;height:64px}\n"
    ".achip.file .atag{background:rgba(255,255,255,.07);border-color:transparent;color:var(--muted)}",
    "css")

p.write_text(src, encoding="utf-8")
print("Done. Backup: dost_web.py.bak2" if not miss else "Done, but not found: " + ", ".join(miss))
print("Now restart dost_web.py and press Ctrl+F5 in the browser.")
