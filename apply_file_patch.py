"""
Adds "AI can create files" to dost_web.py: any text file, real Word (.docx), folders, and Download all (.zip).

Usage (PowerShell, in the folder that has dost_web.py):
    python apply_file_patch.py
    python apply_file_patch.py "C:\\path\\to\\dost_web.py"

A backup is saved as dost_web.py.bak first. Running it twice is safe.
"""
import shutil
import sys
from pathlib import Path

target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("dost_web.py")
if not target.exists():
    sys.exit(f"Could not find {target}. Put this script next to dost_web.py or pass the path.")

text = target.read_text(encoding="utf-8")
if "function makeDocx(" in text:
    sys.exit("dost_web.py already has the file-creation patch. Nothing to do.")


def rep(src, old, new, label):
    n = src.count(old)
    if n != 1:
        sys.exit(f"Patch step '{label}' failed: expected 1 match, found {n}. "
                 "Your dost_web.py differs from the version I patched. Nothing was changed.")
    return src.replace(old, new)


# ---------------------------------------------------------------- 1. prompts
text = rep(text,
    "- When the user asks for a file, put its full contents in one fenced block whose info string is the language, then the filename, e.g. ```html index.html. For an image, logo or illustration, write it as SVG in an ```svg block; Dost shows it and offers a download.",
    "- When the user asks for a file, put its full contents in one fenced block whose info string is the language, then the filename, e.g. ```html index.html. You can create any text-based file (code, HTML, CSS, JSON, CSV, Markdown, TXT, SQL, config files) and Word documents: for a Word file use ```docx report.docx with Markdown-style content (# headings, - bullets, **bold**). For several files, use one block per file and put folders in the name, e.g. ```js src/app.js; the user gets a Download all (.zip) button. You cannot make PDF or Excel binaries directly: offer HTML (print to PDF), DOCX, or CSV (opens in Excel). For an image, logo or illustration, write it as SVG in an ```svg block; Dost shows it and offers a download.",
    "SYSTEM_PROMPT")

text = rep(text,
    "- Prefer simple, readable, secure code, and the standard library when it is enough.",
    "- Create every requested file as its own block named \"language path/filename\" (e.g. ```python app/main.py) so the user can download each one or all as a ZIP. Word documents use ```docx name.docx.\n"
    "- Prefer simple, readable, secure code, and the standard library when it is enough.",
    "CODE_PROMPT")

text = rep(text,
    '    "- Match the user\'s language and writing style, including Roman Urdu versus Urdu script. Keep code and identifiers in English.")',
    '    "- When creating project files, give each file its own fenced block named like ```html site/index.html (folders allowed). The user can download all of them as one ZIP.\\n"\n'
    '    "- Match the user\'s language and writing style, including Roman Urdu versus Urdu script. Keep code and identifiers in English.")',
    "BUILD_PROMPT")

# ---------------------------------------------------------------- 2. CSS
text = rep(text,
    "@media(prefers-reduced-motion:reduce)",
    ".zipbar{margin:.2em 0 1em;display:flex}\n"
    ".dlall{padding:8px 14px;border-radius:10px;background:var(--grad);color:#fff;font-size:13px;font-weight:600;box-shadow:0 4px 14px rgba(124,92,255,.35)}\n"
    ".dlall:hover{filter:brightness(1.08)}\n"
    "@media(prefers-reduced-motion:reduce)",
    "CSS")

# ---------------------------------------------------------------- 3. JavaScript
text = rep(text, "const FILE_EXT = { python: 'py',", "const FILE_EXT = { docx: 'docx', python: 'py',", "FILE_EXT")

HELPERS = r"""/* ---------- file builders: ZIP + DOCX (no libraries needed) ---------- */
const CRC_T = (() => { const t = []; for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
function crc32(b) { let c = -1; for (let i = 0; i < b.length; i++) c = CRC_T[(c ^ b[i]) & 255] ^ (c >>> 8); return (c ^ -1) >>> 0; }
function makeZip(files) {
  const enc = new TextEncoder(), parts = [], central = []; let offset = 0;
  files.forEach(f => {
    const name = enc.encode(f.name), data = f.data, crc = crc32(data);
    const lh = new DataView(new ArrayBuffer(30));
    lh.setUint32(0, 0x04034b50, true); lh.setUint16(4, 20, true); lh.setUint16(6, 0x0800, true); lh.setUint16(8, 0, true);
    lh.setUint16(10, 0, true); lh.setUint16(12, 33, true); lh.setUint32(14, crc, true); lh.setUint32(18, data.length, true);
    lh.setUint32(22, data.length, true); lh.setUint16(26, name.length, true); lh.setUint16(28, 0, true);
    parts.push(lh, name, data);
    const ch = new DataView(new ArrayBuffer(46));
    ch.setUint32(0, 0x02014b50, true); ch.setUint16(4, 20, true); ch.setUint16(6, 20, true); ch.setUint16(8, 0x0800, true);
    ch.setUint16(10, 0, true); ch.setUint16(12, 0, true); ch.setUint16(14, 33, true); ch.setUint32(16, crc, true);
    ch.setUint32(20, data.length, true); ch.setUint32(24, data.length, true); ch.setUint16(28, name.length, true);
    ch.setUint32(42, offset, true);
    central.push(ch, name);
    offset += 30 + name.length + data.length;
  });
  const csize = central.reduce((n, p) => n + p.byteLength, 0);
  const end = new DataView(new ArrayBuffer(22));
  end.setUint32(0, 0x06054b50, true); end.setUint16(8, files.length, true); end.setUint16(10, files.length, true);
  end.setUint32(12, csize, true); end.setUint32(16, offset, true);
  return new Blob([...parts, ...central, end], { type: 'application/zip' });
}
function makeDocx(text) {
  const x = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  const runs = (s, bold, size) => s.split(/\*\*(.+?)\*\*/).map((t, i) => t ? '<w:r><w:rPr>' + ((bold || i % 2) ? '<w:b/>' : '') + (size ? '<w:sz w:val="' + size + '"/>' : '') + '</w:rPr><w:t xml:space="preserve">' + x(t) + '</w:t></w:r>' : '').join('');
  const body = text.replace(/\r/g, '').split('\n').map(line => {
    let m;
    if ((m = line.match(/^(#{1,3})\s+(.*)$/))) return '<w:p><w:pPr><w:spacing w:before="240" w:after="120"/></w:pPr>' + runs(m[2], true, [40, 32, 28][m[1].length - 1]) + '</w:p>';
    if ((m = line.match(/^\s*[-*]\s+(.*)$/))) return '<w:p><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr>' + runs('\u2022  ' + m[1]) + '</w:p>';
    if ((m = line.match(/^\s*(\d+[.)])\s+(.*)$/))) return '<w:p><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr>' + runs(m[1] + '  ' + m[2]) + '</w:p>';
    return line.trim() ? '<w:p>' + runs(line) + '</w:p>' : '<w:p/>';
  }).join('');
  const enc = new TextEncoder(), H = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
  return makeZip([
    { name: '[Content_Types].xml', data: enc.encode(H + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>') },
    { name: '_rels/.rels', data: enc.encode(H + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>') },
    { name: 'word/document.xml', data: enc.encode(H + '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + body + '</w:body></w:document>') }
  ]);
}
function fileBlob(name, text) {
  if (/\.docx$/i.test(name)) return new Blob([makeDocx(text)], { type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' });
  return new Blob([/\.csv$/i.test(name) ? '\ufeff' + text : text], { type: 'text/plain;charset=utf-8' });
}
function saveBlob(blob, name) {
  const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = name;
  document.body.appendChild(a); a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}
"""
text = rep(text, "function codeBlock(b) {", HELPERS + "function codeBlock(b) {", "helpers")

text = rep(text,
    "const name = (b.name || '').replace(/[^\\w.\\-]/g, '').slice(0, 80) || ('dost-code.' + (FILE_EXT[lang] || 'txt'));",
    "const name = (b.name || '').replace(/[^\\w.\\-\\/]/g, '').replace(/^\\/+/, '').replace(/\\.\\.+/g, '.').slice(0, 100) || ('dost-code.' + (FILE_EXT[lang] || 'txt'));",
    "codeBlock name")

text = rep(text,
    "src = src.replace(/```([\\w+#.-]*)(?:[ \\t]+([\\w.\\-]+))?[ \\t]*\\n?([\\s\\S]*?)(```|$)/g, (m, lang, name, code) => {",
    "src = src.replace(/```([\\w+#.-]*)(?:[ \\t]+([\\w.\\-\\/]+))?[ \\t]*\\n?([\\s\\S]*?)(```|$)/g, (m, lang, name, code) => {",
    "markdown regex")

text = rep(text,
    "  flush(); closeList();\n  return html;",
    "  flush(); closeList();\n"
    "  if (blocks.filter(b => b.name).length >= 2) html += '<div class=\"zipbar\"><button type=\"button\" class=\"dlall\">Download all (.zip)</button></div>';\n"
    "  return html;",
    "zip button")

CLICK = r"""$('#messages').addEventListener('click', e => {
  const all = e.target.closest('.dlall');
  if (all) {
    const seen = new Set(), files = [];
    all.closest('.bubble').querySelectorAll('.code[data-name]').forEach(box => {
      let n = box.dataset.name; if (seen.has(n)) { const i = n.lastIndexOf('.'); n = i > 0 ? n.slice(0, i) + '-2' + n.slice(i) : n + '-2'; }
      seen.add(n);
      files.push({ name: n, blob: fileBlob(n, box.querySelector('code').textContent) });
    });
    Promise.all(files.map(f => f.blob.arrayBuffer().then(b => ({ name: f.name, data: new Uint8Array(b) })))).then(fs => saveBlob(makeZip(fs), 'dost-files.zip'));
    return;
  }
  const dl = e.target.closest('.dl');
  if (dl) {
    const box = dl.closest('.code');
    const n = box.dataset.name || 'dost-code.txt';
    saveBlob(fileBlob(n, box.querySelector('code').textContent), n.split('/').pop());
    return;
  }
  const b = e.target.closest('.copy'); if (!b) return;
  const code = b.closest('.code').querySelector('code').textContent;
  navigator.clipboard.writeText(code).then(() => { b.textContent = 'Copied'; setTimeout(() => { b.textContent = 'Copy'; }, 1500); });
});

"""
start_marker = "$('#messages').addEventListener('click', e => {"
end_marker = "/* ---------- attachments: pasted text + code files ---------- */"
if text.count(start_marker) != 1 or text.count(end_marker) != 1:
    sys.exit("Patch step 'click handler' failed: markers not found exactly once. Nothing was changed.")
s = text.index(start_marker)
e = text.index(end_marker)
if e < s:
    sys.exit("Patch step 'click handler' failed: unexpected order. Nothing was changed.")
text = text[:s] + CLICK + text[e:]

# ---------------------------------------------------------------- save
backup = target.with_name(target.name + ".bak")
shutil.copy2(target, backup)
target.write_text(text, encoding="utf-8", newline="")
print(f"Done. Patched {target.name}. Backup saved as {backup.name}.")
print("Restart dost_web.py and hard-refresh the page (Ctrl+F5).")
