"""
Separate patch: the Code pill shows only 4 random ideas (Build mode too).
Run in the same folder as dost_web.py:
    .\\.venv\\Scripts\\python.exe patch_code_pill.py

Backup is saved as dost_web.py.bak3. Safe to run twice.
"""
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")

OLD = "const codeIdeas = (self ? BUILD_SUGGESTIONS : CODE_SUGGESTIONS).map(x => x[1]);"
NEW = "const codeIdeas = chooseSuggestions(self ? BUILD_SUGGESTIONS : CODE_SUGGESTIONS).map(x => x[1]);"

if NEW in src:
    print("Already applied; no changes made.")
    raise SystemExit(0)
if src.count(OLD) != 1:
    raise SystemExit("Could not find the codeIdeas line exactly once. Send me dost_web.py and I will adjust the patch.")

shutil.copy(p, p.with_name("dost_web.py.bak3"))
p.write_text(src.replace(OLD, NEW), encoding="utf-8")
print("Done. The Code pill now shows 4 random ideas.")
print("Backup saved as dost_web.py.bak3. Restart dost_web.py and refresh with Ctrl+F5.")
