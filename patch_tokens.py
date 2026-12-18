"""
Makes the chat reply length configurable with CHAT_MAX_TOKENS (default 4000, unchanged).
Groq counts the requested output tokens against your per-minute limit, so a lower value
stops the "Request too large ... output tokens per minute" errors.

Run in the same folder as dost_web.py:
    .\\.venv\\Scripts\\python.exe patch_tokens.py

Then add to dost.env:
    CHAT_MAX_TOKENS=800
    CODE_MAX_TOKENS=2000

Backup is saved as dost_web.py.bak8. Safe to run twice.
"""
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
if '_env_int("CHAT_MAX_TOKENS", 4000)' in src:
    print("Already applied; no changes made.")
    raise SystemExit(0)

OLD = '    "chat": {"max_tokens": 4000,'
NEW = '    "chat": {"max_tokens": _env_int("CHAT_MAX_TOKENS", 4000),'
if src.count(OLD) != 1:
    raise SystemExit("Could not find the chat max_tokens line exactly once. Send me dost_web.py and I will adjust the patch.")

shutil.copy(p, p.with_name("dost_web.py.bak8"))
p.write_text(src.replace(OLD, NEW), encoding="utf-8")
print("Done. Chat length is now set by CHAT_MAX_TOKENS in dost.env (default 4000).")
print("Backup saved as dost_web.py.bak8. Restart dost_web.py and refresh with Ctrl+F5.")
