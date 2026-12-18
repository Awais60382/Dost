"""
Fixes: TypeError: Messages.stream() got an unexpected keyword argument 'temperature'
The installed anthropic package is older than the Claude models expect. This patch makes
Dost retry the request without 'temperature' when the package rejects it.

Better fix (run in your activated venv first):
    python -m pip install -U anthropic

Run this patch in the same folder as dost_web.py:
    .\\.venv\\Scripts\\python.exe patch_temperature.py

Backup is saved as dost_web.py.bak7. Safe to run twice.
"""
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
if "(CLAUDE_ERRORS + (TypeError,))" in src:
    print("Already applied; no changes made.")
    raise SystemExit(0)

OLD_EXCEPT = "        except CLAUDE_ERRORS as e:\n"
OLD_CLASSIFY = ('            kind, _ = classify(e)\n'
                '            if kind == "bad" and with_temperature and "temperature" in str(e).lower():\n'
                '                continue  # this model rejects a custom temperature: retry without it\n')
NEW_EXCEPT = "        except (CLAUDE_ERRORS + (TypeError,)) as e:\n"
NEW_CLASSIFY = ('            if with_temperature and "temperature" in str(e).lower():\n'
                '                continue  # this SDK or model does not accept a custom temperature: retry without it\n'
                '            kind, _ = classify(e)\n')

misses = [name for name, old in (("except line", OLD_EXCEPT), ("temperature retry", OLD_CLASSIFY))
          if src.count(old) != 1]
if misses:
    raise SystemExit("Could not find these parts exactly once: " + ", ".join(misses)
                     + ". Send me dost_web.py and I will adjust the patch.")

shutil.copy(p, p.with_name("dost_web.py.bak7"))
src = src.replace(OLD_EXCEPT, NEW_EXCEPT).replace(OLD_CLASSIFY, NEW_CLASSIFY)
p.write_text(src, encoding="utf-8")
print("Done. Claude requests now retry without temperature if the package rejects it.")
print("Also run:  python -m pip install -U anthropic   (recommended)")
print("Backup saved as dost_web.py.bak7. Restart dost_web.py and refresh with Ctrl+F5.")
