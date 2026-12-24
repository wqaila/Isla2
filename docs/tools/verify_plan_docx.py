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
required = (
    "修订日期 2026-12-21",
    "0.4 2026-12-21 复核",
    "0.5 本次合并记录",
    "5.0.1 2026-12-21 状态复核",
    "10 轮 ASR 为空",
    "889.4 MB 权重已放到服务端默认目录",
    "7 条非空 partial",
    "S1-2 主机侧验收已完成",
    "板上 partial 显示和首字 ≤800ms 转为 P2 体验优化",
    "20/20 轮都有可核对的有效 ASR",
    "不作为 Sprint 1 阻塞项",
    "每设备令牌映射 / 吊销代码已并入",
    "token 上限 / 熔断代码已写但默认关闭",
    "本机已有管理台；离线部署包已备好但未在 Linux 实跑",
    "c693f10",
    "E2E-01",
)
missing = [key for key in required if key not in doc]
stale = (
    "真机 20/20 通过",
    "paraformer-zh-streaming` 未放入 `_models/`",
    "流式模型权重未到位",
    "流式 ASR 权重目前没有放在服务端能加载的本地目录",
    "所有板子共用一个静态串",
    "缺 LLM 提取、权限、导出",
)
left_stale = [key for key in stale if key in doc]
footer_text = " ".join(re.findall(r"<w:t[^>]*>(.*?)</w:t>", footer, re.S))
print("missing current-state checks:", missing)
print("stale-state checks still present:", left_stale)
print("modified:", re.findall(r"<dcterms:modified[^>]*>(.*?)</dcterms:modified>", core))
if missing or left_stale or "2026-12-21" not in footer_text or doc.count(BACKTICK):
    raise SystemExit(1)
