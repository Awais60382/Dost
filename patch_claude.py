"""
Run once in the same folder as dost_web.py:
    .\.venv\Scripts\python.exe patch_claude.py
Claude replies that fail (or come back empty) now show the real reason in the chat
and print the full error in the terminal, instead of "[No reply received]".
"""
import shutil
from pathlib import Path

p = Path(__file__).with_name("dost_web.py")
src = p.read_text(encoding="utf-8")
shutil.copy(p, p.with_name("dost_web.py.bak3"))
miss = []


def rep(old, new, name):
    global src
    if old not in src:
        miss.append(name)
        return
    src = src.replace(old, new, 1)


rep('''                        sent = True
                        out(text)
            return None
        except CLAUDE_ERRORS as e:
''', '''                        sent = True
                        out(text)
            if not sent:
                return f"[Error: {entry['label']} sent an empty reply. Try again, or pick another model.]"
            return None
        except Exception as e:
            import traceback
            traceback.print_exc()
''', "catch every Claude error")
rep('''}.get(kind, f"[Error: {entry['label']} could not be reached. Try again, or switch to Dost Auto.]")''',
    '''}.get(kind, f"[Error: {entry['label']} failed: {str(e)[:200]}]")''', "show the reason")

p.write_text(src, encoding="utf-8")
print("Done. Backup: dost_web.py.bak3" if not miss else "Done, but not found: " + ", ".join(miss))
print("Now restart dost_web.py and send a message with the Claude model again.")
