"""Generate the revised plan .docx by reusing the original template package.

Only stdlib is used: the original .docx supplies styles / theme / header / footer /
numbering; we regenerate word/document.xml from the Markdown source and rezip.

用法：
    python docs/tools/build_plan_docx.py                  # 重新生成 docs/项目后续开发计划_修订版.docx
    python docs/tools/build_plan_docx.py --out tmp.docx   # 先写到别处校验

模板在 docs/tools/plan_docx_template/：orig.docx 提供样式与编号；
x/word/header1.xml、footer1.xml 是归一后的页眉页脚（脚本负责补「（修订版）」与复核日期）。
"""
from __future__ import annotations

import argparse
import datetime as _dt
import re
import shutil
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
TEMPLATE_DIR = HERE / "plan_docx_template"
HEADER_XML = TEMPLATE_DIR / "x" / "word" / "header1.xml"
FOOTER_XML = TEMPLATE_DIR / "x" / "word" / "footer1.xml"
TEMPLATE = TEMPLATE_DIR / "orig.docx"
OUT = Path(r"D:\xiangmudaima\docs\项目后续开发计划_修订版.docx")
MD = Path(r"D:\xiangmudaima\docs\项目后续开发计划_修订版.md")

# 仓库内相对路径（沿用上面常量里的文件名，换机器也能跑）
OUT = REPO / "docs" / OUT.name
MD = REPO / "docs" / MD.name

NAVY = "1F4E79"
TEAL = "007078"
GREY = "595959"
TEXT_W = 9972  # 12240 - 1134*2 (twips), matches template grid total

W_NS = (
    'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'mc:Ignorable="w14 wp14"'
)


# --------------------------------------------------------------------------- runs
def _run(text: str, *, bold: bool = False, color: str | None = None,
         size: int | None = None, mono: bool = False) -> str:
    if text == "":
        return ""
    rpr = []
    if mono:
        rpr.append('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:eastAsia="Microsoft YaHei"/>')
    if bold:
        rpr.append("<w:b/>")
    if color:
        rpr.append(f'<w:color w:val="{color}"/>')
    if size:
        rpr.append(f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>')
    rpr_xml = f"<w:rPr>{''.join(rpr)}</w:rPr>" if rpr else ""
    parts = []
    for idx, chunk in enumerate(text.split("\n")):
        if idx:
            parts.append("<w:br/>")
        parts.append(f'<w:t xml:space="preserve">{escape(chunk)}</w:t>')
    return f"<w:r>{rpr_xml}{''.join(parts)}</w:r>"


_TOKEN = re.compile(r"(\*\*.+?\*\*|`[^`]+`)")


def runs(text: str, *, bold: bool = False, color: str | None = None,
         size: int | None = None) -> str:
    out = []
    for piece in _TOKEN.split(text):
        if not piece:
            continue
        if piece.startswith("**") and piece.endswith("**") and len(piece) > 4:
            inner = piece[2:-2]
            if "`" in inner:
                # 粗体里还嵌着行内代码（`**0 次产生 `end` 记录**`）：
                # 递归处理，去掉反引号并保留等宽 + 加粗，
                # 否则 Word 里会直接显示字面反引号。
                out.append(runs(inner, bold=True, color=color, size=size))
            else:
                out.append(_run(inner, bold=True, color=color, size=size))
        elif piece.startswith("`") and piece.endswith("`") and len(piece) > 2:
            out.append(_run(piece[1:-1], bold=bold, color="C7254E", size=size, mono=True))
        else:
            out.append(_run(piece, bold=bold, color=color, size=size))
    return "".join(out)


def para(inner: str, ppr: str = "") -> str:
    return f"<w:p>{'<w:pPr>' + ppr + '</w:pPr>' if ppr else ''}{inner}</w:p>"


# --------------------------------------------------------------------------- blocks
def heading(level: int, text: str) -> str:
    style = {1: "Heading1", 2: "Heading2", 3: "Heading3"}[level]
    return para(runs(text), f'<w:pStyle w:val="{style}"/>')


def body(text: str) -> str:
    return para(runs(text), '<w:spacing w:before="60" w:after="60"/>')


def quote(text: str) -> str:
    ppr = (
        '<w:pBdr><w:left w:val="single" w:sz="18" w:space="6" w:color="007078"/></w:pBdr>'
        '<w:shd w:val="clear" w:color="auto" w:fill="F2F8F9"/>'
        '<w:spacing w:before="80" w:after="80"/>'
        '<w:ind w:left="200" w:right="120"/>'
    )
    return para(runs(text, color="203864"), ppr)


def bullet(text: str, ordered_n: int | None = None) -> str:
    marker = f"{ordered_n}." if ordered_n is not None else "•"
    tab = 420 if ordered_n is not None else 260
    ppr = (
        f'<w:tabs><w:tab w:val="left" w:pos="{tab}"/></w:tabs>'
        '<w:spacing w:before="20" w:after="20"/>'
        f'<w:ind w:left="{tab}" w:hanging="240"/>'
    )
    return para(_run(marker, color=TEAL, bold=True) + '<w:r><w:tab/></w:r>' + runs(text), ppr)


def code_block(lines: list[str]) -> str:
    ppr = (
        '<w:shd w:val="clear" w:color="auto" w:fill="F5F5F5"/>'
        '<w:pBdr><w:top w:val="single" w:sz="4" w:space="4" w:color="D0D0D0"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="4" w:color="D0D0D0"/></w:pBdr>'
        '<w:spacing w:before="40" w:after="40" w:line="240" w:lineRule="auto"/>'
        '<w:ind w:left="120" w:right="120"/>'
    )
    text = "\n".join(lines)
    return para(_run(text, size=17, mono=True, color="333333"), ppr)


def _col_widths(n: int, spec: dict[int, int]) -> list[int]:
    fixed = [0] * n
    free = []
    for i in range(n):
        if i in spec:
            fixed[i] = spec[i]
        else:
            free.append(i)
    remain = TEXT_W - sum(fixed)
    if not free:
        total = sum(fixed) or 1
        return [int(TEXT_W * f / total) for f in fixed]
    each = remain // len(free)
    widths = list(fixed)
    for i in free:
        widths[i] = each
    widths[-1] = TEXT_W - sum(widths[:-1])
    return widths


def table(header: list[str], rows: list[list[str]], spec: dict[int, int] | None = None,
          size: int = 18) -> str:
    spec = spec or {}
    n = len(header)
    for r in rows:
        if len(r) != n:
            raise ValueError(f"table column mismatch: header={len(header)} row={len(r)} {r}")
    widths = _col_widths(n, spec)
    grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
    tblpr = (
        '<w:tblPr><w:tblStyle w:val="TableGrid"/>'
        f'<w:tblW w:type="dxa" w:w="{TEXT_W}"/>'
        '<w:tblLayout w:type="fixed"/>'
        '<w:tblLook w:firstColumn="1" w:firstRow="1" w:lastColumn="0" w:lastRow="0" '
        'w:noHBand="1" w:noVBand="1" w:val="04A0"/></w:tblPr>'
    )
    out = [f"<w:tbl>{tblpr}<w:tblGrid>{grid}</w:tblGrid>"]

    def cell(text: str, w: int, *, head: bool = False, shade: str | None = None) -> str:
        tcpr = f'<w:tcW w:type="dxa" w:w="{w}"/>'
        if shade:
            tcpr += f'<w:shd w:val="clear" w:color="auto" w:fill="{shade}"/>'
        tcpr += '<w:vAlign w:val="center"/>'
        ppr = '<w:spacing w:before="0" w:after="0" w:line="252" w:lineRule="auto"/>'
        inner = runs(text, bold=head, color="FFFFFF" if head else None, size=size)
        return f"<w:tc><w:tcPr>{tcpr}</w:tcPr>{para(inner, ppr)}</w:tc>"

    trpr = '<w:trPr><w:tblHeader/><w:cantSplit/></w:trPr>'
    out.append("<w:tr>" + trpr + "".join(cell(h, widths[i], head=True, shade=NAVY)
                                         for i, h in enumerate(header)) + "</w:tr>")
    for ri, r in enumerate(rows):
        shade = "F2F2F2" if ri % 2 else None
        tr = "<w:tr><w:trPr><w:cantSplit/></w:trPr>" + "".join(
            cell(c, widths[i], shade=shade) for i, c in enumerate(r)) + "</w:tr>"
        out.append(tr)
    out.append("</w:tbl>")
    # small spacer paragraph after tables (Word needs a paragraph between tables)
    out.append(para("", '<w:spacing w:before="0" w:after="40"/>'))
    return "".join(out)


# --------------------------------------------------------------------------- markdown
def split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    cells = re.split(r"(?<!\\)\|", body)
    return [c.strip().replace("\\|", "|") for c in cells]


def is_sep(line: str) -> bool:
    return bool(re.fullmatch(r"\s*\|?[\s:\-|]+\|?\s*", line)) and "-" in line


TABLE_SPECS = {
    3: {0: 2800, 1: 1300},
    4: {0: 3000},
    5: {0: 700, 1: 2000},
    6: {0: 500, 1: 1500},
}


def convert(md: str) -> list[str]:
    lines = md.splitlines()
    out: list[str] = []
    i = 0
    first_h1 = True
    prev_was_h1 = False
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        if stripped.startswith("```"):
            block = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                block.append(lines[i])
                i += 1
            i += 1
            out.append(code_block(block))
            prev_was_h1 = False
            continue

        if stripped.startswith("|"):
            header = split_row(stripped)
            j = i + 1
            rows = []
            while j < len(lines) and lines[j].strip().startswith("|"):
                if not is_sep(lines[j]):
                    rows.append(split_row(lines[j]))
                j += 1
            n = len(header)
            out.append(table(header, rows, TABLE_SPECS.get(n)))
            i = j
            prev_was_h1 = False
            continue

        if stripped == "---":
            i += 1
            continue

        m = re.match(r"^(#{1,3})\s+(.*)$", stripped)
        if m:
            level = len(m.group(1))
            text = m.group(2).strip()
            if first_h1 and level == 1:
                # title page block
                out.append(para(_run("次元星徽", bold=True, color=TEAL, size=36),
                                '<w:spacing w:before="1200"/><w:jc w:val="center"/>'))
                out.append(para(_run(text, color=NAVY, size=50),
                                '<w:pStyle w:val="Title"/><w:jc w:val="center"/>'))
                out.append(para(_run("从核心功能稳定到长期运营与产品化的完整路线图（修订版）",
                                     color=GREY, size=22), '<w:jc w:val="center"/>'))
                out.append(para(_run("适用对象：项目开发团队、技术评审人员及后续开发 Agent",
                                     color=GREY, size=19), '<w:spacing w:before="120"/><w:jc w:val="center"/>'))
                out.append(para(_run("修订日期 2026-12-05　·　核对范围 zjy2 / zjy9 / zjy13 / zjy14 / 板上固件 yuanma",
                                     color=GREY, size=19), '<w:spacing w:after="200"/><w:jc w:val="center"/>'))
                out.append(para('<w:r><w:br w:type="page"/></w:r>'))
                first_h1 = False
                i += 1
                continue
            out.append(heading(level, text))
            prev_was_h1 = level == 1
            i += 1
            continue

        if stripped.startswith(">"):
            text = stripped.lstrip(">").strip()
            if text:
                out.append(quote(text))
            prev_was_h1 = False
            i += 1
            continue

        m = re.match(r"^(\d+)\.\s+(.*)$", stripped)
        if m:
            out.append(bullet(m.group(2), int(m.group(1))))
            i += 1
            continue

        if re.match(r"^[-*]\s+", stripped):
            out.append(bullet(re.sub(r"^[-*]\s+", "", stripped)))
            i += 1
            continue

        if stripped == "":
            i += 1
            continue

        out.append(body(stripped))
        prev_was_h1 = False
        i += 1
    return out


# --------------------------------------------------------------------------- package
DOC_HEAD = (
    "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>\n"
    f"<w:document {W_NS}><w:body>"
)
SECT = (
    '<w:sectPr><w:headerReference w:type="default" r:id="rId9"/>'
    '<w:footerReference w:type="default" r:id="rId10"/>'
    '<w:pgSz w:w="12240" w:h="15840"/>'
    '<w:pgMar w:top="1020" w:right="1134" w:bottom="1020" w:left="1134" '
    'w:header="720" w:footer="720" w:gutter="0"/>'
    '<w:cols w:space="720"/><w:docGrid w:linePitch="360"/></w:sectPr>'
)

CORE = (
    "<?xml version='1.0' encoding='UTF-8' standalone='yes'?>\n"
    '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
    'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
    'xmlns:dcmitype="http://purl.org/dc/dcmitype/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
    "<dc:title>次元星徽 项目后续开发计划（修订版）</dc:title>"
    "<dc:subject>后续开发路线图</dc:subject>"
    "<dc:creator>次元星徽项目组</dc:creator>"
    "<cp:keywords>次元星徽; ESP32-S3; zjy13; zjy14; zjy9</cp:keywords>"
    "<dc:description>基于仓库现状修订，校准已完成项并补充遗漏议题</dc:description>"
    "<cp:lastModifiedBy>次元星徽项目组</cp:lastModifiedBy><cp:revision>1</cp:revision>"
    f'<dcterms:created xsi:type="dcterms:W3CDTF">{_dt.date.today().isoformat()}T00:00:00Z</dcterms:created>'
    f'<dcterms:modified xsi:type="dcterms:W3CDTF">{_dt.date.today().isoformat()}T00:00:00Z</dcterms:modified>'
    "</cp:coreProperties>"
)


def main() -> int:
    ap = argparse.ArgumentParser(description="从 Markdown 重新生成计划文档 Word 版")
    ap.add_argument("--md", default=str(MD), help="Markdown 源文件")
    ap.add_argument("--out", default=str(OUT), help="输出 docx 路径")
    args = ap.parse_args()

    md_path = Path(args.md)
    out_path = Path(args.out)
    md = md_path.read_text(encoding="utf-8")
    blocks = convert(md)
    document = DOC_HEAD + "".join(blocks) + SECT + "</w:body></w:document>"

    # 模板页眉已归一（不含「（修订版）」），这里去掉可能残留的再统一补一次，
    # 避免模板被改回带后缀时生成出两个「（修订版）」。
    header = HEADER_XML.read_text(encoding="utf-8").replace("（修订版）", "")
    header = header.replace("次元星徽｜项目后续开发计划", "次元星徽｜项目后续开发计划（修订版）")
    footer = FOOTER_XML.read_text(encoding="utf-8")
    if "2026-12-18" not in footer:
        # 模板页脚已带 2026-12-05 但没有复核日期时，在这里补；
        # 原始模板（页脚写「完整记录版」）由下面那行 replace 兜底。
        footer = footer.replace("2026-12-05", "2026-12-05 · 2026-12-18 复核")
    footer = footer.replace(
        "完整记录版", "修订版 · 依据仓库现状校准 · 2026-12-05 · 2026-12-18 复核"
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_suffix(".docx.tmp")
    parts: dict[str, bytes] = {}
    with zipfile.ZipFile(TEMPLATE) as src:
        for name in src.namelist():
            if name == "docProps/thumbnail.jpeg":
                continue  # stale preview from template; Word regenerates it
            parts[name] = src.read(name)
    parts["_rels/.rels"] = re.sub(
        r'<Relationship Id="rId2"[^>]*thumbnail[^>]*/>', "", parts["_rels/.rels"].decode("utf-8")
    ).encode("utf-8")
    parts["word/document.xml"] = document.encode("utf-8")
    parts["word/header1.xml"] = header.encode("utf-8")
    parts["word/footer1.xml"] = footer.encode("utf-8")
    parts["docProps/core.xml"] = CORE.encode("utf-8")

    order = ["[Content_Types].xml", "_rels/.rels"] + sorted(
        n for n in parts if n not in ("[Content_Types].xml", "_rels/.rels"))
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for name in order:
            dst.writestr(name, parts[name])
    shutil.move(str(tmp), str(out_path))
    print(f"wrote {out_path} ({out_path.stat().st_size} bytes, {len(blocks)} blocks)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
