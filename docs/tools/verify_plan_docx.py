"""校验重新生成的 docx：页眉页脚、关键新增内容、是否残留字面反引号。"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

P = Path(r"D:\xiangmudaima\docs\项目后续开发计划_修订版.docx")
# 仓库内相对路径；可用 PLAN_DOCX 覆盖（校验临时产物时用）
_HERE = Path(__file__).resolve().parent
P = Path(os.environ.get("PLAN_DOCX") or (_HERE.parent / P.name))
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
BACKTICK = chr(96)

with zipfile.ZipFile(P) as z:
    names = z.namelist()
    root = ET.fromstring(z.read("word/document.xml"))
    header = z.read("word/header1.xml").decode("utf-8")
    footer = z.read("word/footer1.xml").decode("utf-8")
    core = z.read("docProps/core.xml").decode("utf-8")

paras: list[str] = []
for para in root.iter(W + "p"):
    buf: list[str] = []
    for node in para.iter():
        if node.tag == W + "t":
            buf.append(node.text or "")
        elif node.tag == W + "br":
            buf.append("\n")
    paras.append("".join(buf))
doc = "\n".join(paras)

print(f"parts={len(names)} paragraphs={len(paras)} chars={len(doc)}")
print("header:", re.findall(r"<w:t[^>]*>(.*?)</w:t>", header, re.S))
print("footer:", re.findall(r"<w:t[^>]*>(.*?)</w:t>", footer, re.S))
print("literal backticks in body:", doc.count(BACKTICK))
for key in ("0.4 2026-12-18 复核", "0.5 本次合并记录", "5.0.1 2026-12-18 进度", "c693f10", "E2E-01"):
    print(f"has {key!r}:", key in doc)
print("modified:", re.findall(r"<dcterms:modified[^>]*>(.*?)</dcterms:modified>", core))
