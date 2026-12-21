"""Validate the generated .docx: well-formed XML, text parity with the Markdown, table sanity."""
from __future__ import annotations

import os
import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

DOCX = Path(r"D:\xiangmudaima\docs\项目后续开发计划_修订版.docx")
MD = Path(r"D:\xiangmudaima\docs\项目后续开发计划_修订版.md")
# 仓库内相对路径；可用 PLAN_DOCX / PLAN_MD 覆盖（校验临时产物时用）
_HERE = Path(__file__).resolve().parent
_DOCS = _HERE.parent
DOCX = Path(os.environ.get("PLAN_DOCX") or (_DOCS / DOCX.name))
MD = Path(os.environ.get("PLAN_MD") or (_DOCS / MD.name))

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"

errors: list[str] = []

with zipfile.ZipFile(DOCX) as z:
    names = z.namelist()
    for part in ("[Content_Types].xml", "_rels/.rels", "word/document.xml",
                 "word/header1.xml", "word/footer1.xml", "docProps/core.xml", "word/styles.xml"):
        if part not in names:
            errors.append(f"missing part {part}")
    for part in names:
        if not part.endswith((".xml", ".rels")):
            continue
        try:
            ET.fromstring(z.read(part))
        except ET.ParseError as exc:
            errors.append(f"XML parse error in {part}: {exc}")
    rels = z.read("_rels/.rels").decode("utf-8")
    if "thumbnail" in rels:
        errors.append("thumbnail relationship still present")
    root = ET.fromstring(z.read("word/document.xml"))

# ---- text extraction
paras: list[str] = []
for p in root.iter(W + "p"):
    buf = []
    for node in p.iter():
        if node.tag == W + "t":
            buf.append(node.text or "")
        elif node.tag == W + "br":
            buf.append("\n")
        elif node.tag == W + "tab":
            buf.append(" ")
    paras.append("".join(buf))
doc_text = "\n".join(paras)

# ---- tables
tables = list(root.iter(W + "tbl"))
bad_tables = []
for t in tables:
    rows = t.findall(W + "tr")
    widths = {len(r.findall(W + "tc")) for r in rows}
    if len(widths) != 1:
        bad_tables.append([len(r.findall(W + "tc")) for r in rows])
if bad_tables:
    errors.append(f"ragged tables: {bad_tables}")

# ---- parity checks: every md table cell must appear in doc text
md = MD.read_text(encoding="utf-8")
md_cells = 0
for line in md.splitlines():
    s = line.strip()
    if s.startswith("|") and not re.fullmatch(r"[\s:\-|]+", s):
        for cell in [c.strip() for c in s.strip("|").split("|")]:
            md_cells += 1
            plain = cell.replace("**", "").replace("`", "").replace("\\|", "|")
            if plain and plain not in doc_text:
                errors.append(f"cell missing from docx: {plain[:60]!r}")
doc_cells = sum(len(r.findall(W + "tc")) for t in tables for r in t.findall(W + "tr"))

# ---- headings order
heads = []
for p in root.iter(W + "p"):
    ppr = p.find(W + "pPr")
    if ppr is None:
        continue
    st = ppr.find(W + "pStyle")
    if st is not None and st.get(W + "val", "").startswith("Heading"):
        txt = "".join(n.text or "" for n in p.iter(W + "t"))
        heads.append((st.get(W + "val"), txt))

print(f"parts={len(names)} tables={len(tables)} doc_cells={doc_cells} md_cells={md_cells}")
print(f"paragraphs={len(paras)} chars={len(doc_text)}")
print("headings:")
for lvl, txt in heads:
    print(f"  {lvl}: {txt}")
if errors:
    print("\nERRORS:")
    for e in errors[:40]:
        print("  -", e)
    raise SystemExit(1)
print("\nOK: well-formed XML, tables rectangular, markdown cells all present")
