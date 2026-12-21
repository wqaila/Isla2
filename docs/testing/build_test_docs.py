from __future__ import annotations

import argparse
import csv
import re
import sys
import zipfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape


DIRECTORY = Path(__file__).resolve().parent
SOURCE = DIRECTORY / "次元星徽_技术与性能参数测试方案.md"
DOCUMENT = SOURCE.with_suffix(".docx")
CASES = DIRECTORY / "测试用例与结果台账.csv"
ARCHIVE = DIRECTORY / "次元星徽_测试记录模板.zip"
WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
WORD = "{" + WORD_NS + "}"
PAGE_WIDTH = 11906
TEXT_WIDTH = PAGE_WIDTH - 2268
AREA_NAMES = {
    "HOST": "主机硬件", "HW": "硬件", "FW": "固件", "NET": "网络", "PRO": "协议",
    "ASR": "识别与端点", "LLM": "语言模型", "TTS": "语音与音色",
    "MEM": "记忆", "DB": "数据库", "E2E": "整机",
    "LOAD": "并发与容量", "REL": "稳定性与恢复", "UI": "Web与API",
    "APP": "客户端", "SEC": "安全", "OPS": "运维",
    "DATA": "语料", "TRAIN": "训练与量化", "OPT": "可选能力",
}
CASE_PATTERN = re.compile(r"^(?:" + "|".join(AREA_NAMES) + r")-\d{2}$")
CASE_FIELDS = [
    "case_id", "area", "steps_conditions", "metrics_evidence", "acceptance",
    "scope", "owner", "run_id", "condition_id", "status", "actual_result",
    "issue_id", "evidence_path", "executed_at", "notes",
]
DEFAULT_COVER_LINES = [
    "硬件 · 模型 · 整机 · 并发 · 稳定性",
    "测试方案与结果记录模板｜2026-12-16｜版本 1.0",
    "当前主线：ESP32-S3 + FunASR + 云端 LLM + CosyVoice3",
    "参数依据、测试方法、量化指标、执行入口及验收口径",
]
TEMPLATES = [
    CASES.name, "硬件参数登记表.csv", "模型参数登记表.csv",
    "逐轮性能记录模板.csv", "模型质量记录模板.csv",
    "run_manifest.template.json", "测试报告模板.md",
]


def run(text: str, bold: bool = False, mono: bool = False, color: str = "") -> str:
    properties = []
    if bold:
        properties.append("<w:b/>")
    if mono:
        properties.append('<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:eastAsia="等线"/>')
    if color:
        properties.append(f'<w:color w:val="{color}"/>')
    parts = []
    for index, line in enumerate(text.split("\n")):
        if index:
            parts.append("<w:br/>")
        parts.append(f'<w:t xml:space="preserve">{escape(line)}</w:t>')
    properties_xml = "<w:rPr>" + "".join(properties) + "</w:rPr>" if properties else ""
    return "<w:r>" + properties_xml + "".join(parts) + "</w:r>"


def inline(text: str, bold: bool = False, color: str = "") -> str:
    output = []
    for token in re.split(r"(\*\*.+?\*\*|`[^`]+`)", text):
        if token.startswith("**") and token.endswith("**"):
            output.append(run(token[2:-2], bold=True, color=color))
        elif token.startswith("`") and token.endswith("`"):
            output.append(run(token[1:-1], bold=bold, mono=True, color=color or "7C2740"))
        elif token:
            output.append(run(token, bold=bold, color=color))
    return "".join(output)


def plain(text: str) -> str:
    return text.replace("**", "").replace("`", "")


def paragraph(content: str, properties: str = "") -> str:
    return "<w:p>" + ("<w:pPr>" + properties + "</w:pPr>" if properties else "") + content + "</w:p>"


def cells(line: str) -> list[str]:
    return [part.strip().replace(r"\|", "|") for part in re.split(r"(?<!\\)\|", line.strip().strip("|"))]


def separator(line: str) -> bool:
    return bool(re.fullmatch(r"[\s|:\-]+", line)) and "-" in line


def blocks(markdown: str) -> list[tuple[str, object]]:
    output = []
    lines = markdown.splitlines()
    index = 0
    while index < len(lines):
        text = lines[index].strip()
        if text.startswith("```"):
            code = []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith("```"):
                code.append(lines[index])
                index += 1
            if index == len(lines):
                raise ValueError("Unclosed Markdown code block")
            output.append(("code", code))
        elif text.startswith("|"):
            rows = [cells(text)]
            index += 1
            if index >= len(lines) or not separator(lines[index].strip()):
                raise ValueError(f"Table header has no separator: {text}")
            index += 1
            while index < len(lines) and lines[index].strip().startswith("|"):
                rows.append(cells(lines[index]))
                index += 1
            if any(len(row) != len(rows[0]) for row in rows):
                raise ValueError(f"Non-rectangular Markdown table: {rows[0]}")
            output.append(("table", rows))
            continue
        elif text:
            match = re.match(r"^(#{1,3})\s+(.+)$", text)
            if match:
                output.append(("heading", (len(match.group(1)), match.group(2))))
            elif re.match(r"^[-*]\s+", text):
                output.append(("bullet", re.sub(r"^[-*]\s+", "", text)))
            elif re.match(r"^\d+\.\s+", text):
                output.append(("number", text))
            else:
                output.append(("paragraph", text))
        index += 1
    return output


def table(rows: list[list[str]]) -> str:
    count = len(rows[0])
    if rows[0][0] == "用例ID":
        widths = [1000, 3200, 2400, TEXT_WIDTH - 6600]
    elif count == 2:
        widths = [2400, TEXT_WIDTH - 2400]
    elif count == 3:
        widths = [2000, 3900, TEXT_WIDTH - 5900]
    else:
        widths = [TEXT_WIDTH // count] * count
        widths[-1] = TEXT_WIDTH - sum(widths[:-1])
    properties = (
        '<w:tblPr><w:tblStyle w:val="TableGrid"/>'
        f'<w:tblW w:w="{TEXT_WIDTH}" w:type="dxa"/>'
        '<w:tblLayout w:type="fixed"/>'
        '<w:tblCellMar><w:top w:w="75" w:type="dxa"/><w:left w:w="85" w:type="dxa"/>'
        '<w:bottom w:w="75" w:type="dxa"/><w:right w:w="85" w:type="dxa"/></w:tblCellMar></w:tblPr>'
    )
    output = ["<w:tbl>", properties, "<w:tblGrid>"]
    output.extend(f'<w:gridCol w:w="{width}"/>' for width in widths)
    output.append("</w:tblGrid>")
    for row_index, row in enumerate(rows):
        output.append("<w:tr><w:trPr><w:cantSplit/>" + ("<w:tblHeader/>" if row_index == 0 else "") + "</w:trPr>")
        for column, text in enumerate(row):
            shade = "214E70" if row_index == 0 else ("F0F5F8" if row_index % 2 == 0 else "FFFFFF")
            output.append(
                f'<w:tc><w:tcPr><w:tcW w:w="{widths[column]}" w:type="dxa"/>'
                f'<w:shd w:fill="{shade}"/><w:vAlign w:val="center"/></w:tcPr>'
            )
            output.append(paragraph(
                inline(text, bold=row_index == 0, color="FFFFFF" if row_index == 0 else ""),
                '<w:pStyle w:val="TableText"/>',
            ))
            output.append("</w:tc>")
        output.append("</w:tr>")
    output.append("</w:tbl>")
    output.append(paragraph("", '<w:spacing w:after="80"/>'))
    return "".join(output)


def document_xml(parsed: list[tuple[str, object]], cover_lines: list[str] | None = None) -> str:
    output = []
    cover_lines = DEFAULT_COVER_LINES if cover_lines is None else cover_lines
    headings = [value[1] for kind, value in parsed if kind == "heading" and value[0] == 2]
    first_heading = True
    heading_index = 0
    for kind, value in parsed:
        if kind == "heading":
            level, text = value
            if first_heading:
                output.append(paragraph(run("次元星徽", bold=True, color="007078"), '<w:pStyle w:val="Subtitle"/><w:spacing w:before="1900"/>'))
                output.append(paragraph(run(text, bold=True, color="214E70"), '<w:pStyle w:val="Title"/>'))
                for line in cover_lines:
                    output.append(paragraph(run(line, color="595959"), '<w:pStyle w:val="Subtitle"/>'))
                output.append(paragraph('<w:r><w:br w:type="page"/></w:r>'))
                output.append(paragraph(run("内容导航", bold=True, color="214E70"), '<w:pStyle w:val="Heading1"/>'))
                for number, title in enumerate(headings, 1):
                    link = f'<w:hyperlink w:anchor="chapter_{number}">{run(title, color="214E70")}</w:hyperlink>'
                    output.append(paragraph(link, '<w:spacing w:after="55"/>'))
                output.append(paragraph('<w:r><w:br w:type="page"/></w:r>'))
                first_heading = False
            else:
                style = "Heading1" if level == 2 else "Heading2"
                if level == 2:
                    heading_index += 1
                    content = f'<w:bookmarkStart w:id="{heading_index}" w:name="chapter_{heading_index}"/>' + inline(text) + f'<w:bookmarkEnd w:id="{heading_index}"/>'
                else:
                    content = inline(text)
                output.append(paragraph(content, f'<w:pStyle w:val="{style}"/>'))
        elif kind == "table":
            output.append(table(value))
        elif kind == "code":
            for text in value:
                output.append(paragraph(run(text, mono=True), '<w:pStyle w:val="Code"/>'))
            output.append(paragraph("", '<w:spacing w:after="80"/>'))
        elif kind in ("bullet", "number"):
            prefix = "• " if kind == "bullet" else ""
            output.append(paragraph(inline(prefix + value), '<w:pStyle w:val="ListText"/>'))
        else:
            output.append(paragraph(inline(value)))
    section = (
        '<w:sectPr><w:headerReference w:type="default" r:id="rIdHeader"/>'
        '<w:footerReference w:type="default" r:id="rIdFooter"/>'
        '<w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1080" w:right="1134" w:bottom="1080" w:left="1134" w:header="500" w:footer="500" w:gutter="0"/>'
        '<w:cols w:space="720"/></w:sectPr>'
    )
    return f'<w:document xmlns:w="{WORD_NS}" xmlns:r="{REL_NS}"><w:body>' + "".join(output) + section + "</w:body></w:document>"


def styles_xml() -> str:
    styles = [
        '<w:styles xmlns:w="' + WORD_NS + '"><w:docDefaults><w:rPrDefault><w:rPr>'
        '<w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="等线"/>'
        '<w:sz w:val="21"/><w:lang w:val="en-US" w:eastAsia="zh-CN"/></w:rPr></w:rPrDefault>'
        '<w:pPrDefault><w:pPr><w:spacing w:after="100" w:line="280" w:lineRule="auto"/>'
        '<w:widowControl/><w:wordWrap/></w:pPr></w:pPrDefault></w:docDefaults>',
        '<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>',
    ]
    definitions = {
        "Title": ('<w:jc w:val="center"/><w:spacing w:before="240" w:after="500"/>', '<w:b/><w:sz w:val="48"/>'),
        "Subtitle": ('<w:jc w:val="center"/><w:spacing w:after="200"/>', '<w:sz w:val="23"/>'),
        "Heading1": ('<w:keepNext/><w:keepLines/><w:spacing w:before="300" w:after="160"/><w:outlineLvl w:val="0"/>', '<w:b/><w:sz w:val="30"/><w:color w:val="214E70"/>'),
        "Heading2": ('<w:keepNext/><w:keepLines/><w:spacing w:before="220" w:after="100"/><w:outlineLvl w:val="1"/>', '<w:b/><w:sz w:val="24"/><w:color w:val="007078"/>'),
        "TableText": ('<w:spacing w:after="0" w:line="240" w:lineRule="auto"/>', '<w:sz w:val="18"/>'),
        "ListText": ('<w:ind w:left="260" w:hanging="200"/><w:spacing w:after="80"/>', ''),
        "Code": ('<w:shd w:fill="F3F5F6"/><w:spacing w:after="0" w:line="225" w:lineRule="auto"/>', '<w:rFonts w:ascii="Consolas" w:hAnsi="Consolas" w:eastAsia="等线"/><w:sz w:val="16"/>'),
    }
    for name, (properties, text_properties) in definitions.items():
        styles.append(f'<w:style w:type="paragraph" w:styleId="{name}"><w:name w:val="{name}"/><w:basedOn w:val="Normal"/><w:next w:val="Normal"/><w:pPr>{properties}</w:pPr><w:rPr>{text_properties}</w:rPr></w:style>')
    styles.append('<w:style w:type="table" w:styleId="TableGrid"><w:name w:val="Table Grid"/><w:tblPr><w:tblBorders>')
    for border in ("top", "left", "bottom", "right", "insideH", "insideV"):
        styles.append(f'<w:{border} w:val="single" w:sz="4" w:color="CCD6DD"/>')
    styles.append("</w:tblBorders></w:tblPr></w:style></w:styles>")
    return "".join(styles)


def write_document(
    parsed: list[tuple[str, object]],
    destination: Path = DOCUMENT,
    header_title: str = "次元星徽｜技术与性能参数测试方案",
    metadata_title: str = "次元星徽技术与性能参数测试方案",
    subject: str = "硬件、模型和整机测试",
    footer_label: str = "版本1.0 · 2026-12-16",
    cover_lines: list[str] | None = None,
) -> None:
    package_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
    content_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    overrides = {
        "/word/document.xml": "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml",
        "/word/styles.xml": "application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml",
        "/word/settings.xml": "application/vnd.openxmlformats-officedocument.wordprocessingml.settings+xml",
        "/word/header1.xml": "application/vnd.openxmlformats-officedocument.wordprocessingml.header+xml",
        "/word/footer1.xml": "application/vnd.openxmlformats-officedocument.wordprocessingml.footer+xml",
        "/docProps/core.xml": "application/vnd.openxmlformats-package.core-properties+xml",
    }
    types = f'<Types xmlns="{content_ns}"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/>' + "".join(f'<Override PartName="{name}" ContentType="{kind}"/>' for name, kind in overrides.items()) + '</Types>'
    relationships = f'<Relationships xmlns="{package_ns}"><Relationship Id="rIdDocument" Type="{REL_NS}/officeDocument" Target="word/document.xml"/><Relationship Id="rIdCore" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/></Relationships>'
    document_relationships = f'<Relationships xmlns="{package_ns}">' + "".join(f'<Relationship Id="{identifier}" Type="{REL_NS}/{kind}" Target="{target}"/>' for identifier, kind, target in [
        ("rIdStyles", "styles", "styles.xml"), ("rIdSettings", "settings", "settings.xml"),
        ("rIdHeader", "header", "header1.xml"), ("rIdFooter", "footer", "footer1.xml"),
    ]) + '</Relationships>'
    header = f'<w:hdr xmlns:w="{WORD_NS}">' + paragraph(run(header_title, color="667786"), '<w:jc w:val="right"/>') + '</w:hdr>'
    footer = f'<w:ftr xmlns:w="{WORD_NS}">' + paragraph(run("版本1.0 · 2026-12-16　｜　") + '<w:fldSimple w:instr=" PAGE "/>' , '<w:jc w:val="center"/>') + '</w:ftr>'
    core = '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>次元星徽技术与性能参数测试方案</dc:title><dc:creator>次元星徽项目组</dc:creator><dc:subject>硬件、模型和整机测试</dc:subject><cp:revision>1</cp:revision>' + f'<dcterms:created xsi:type="dcterms:W3CDTF">{timestamp}</dcterms:created><dcterms:modified xsi:type="dcterms:W3CDTF">{timestamp}</dcterms:modified></cp:coreProperties>'
    parts = {
        "[Content_Types].xml": types,
        "_rels/.rels": relationships,
        "word/document.xml": document_xml(parsed, cover_lines),
        "word/styles.xml": styles_xml(),
        "word/settings.xml": f'<w:settings xmlns:w="{WORD_NS}"><w:zoom w:percent="100"/><w:defaultTabStop w:val="420"/></w:settings>',
        "word/_rels/document.xml.rels": document_relationships,
        "word/header1.xml": header,
        "word/footer1.xml": footer,
        "docProps/core.xml": core,
    }
    temporary = destination.with_suffix(".docx.tmp")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in parts.items():
            archive.writestr(name, '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>' + content)
    temporary.replace(destination)
    update_document_metadata(destination, header_title, footer_label, metadata_title, subject)


def update_document_metadata(
    document: Path,
    header_title: str,
    footer_label: str,
    metadata_title: str,
    subject: str,
) -> None:
    namespaces = {
        "w": WORD_NS,
        "cp": "http://schemas.openxmlformats.org/package/2006/metadata/core-properties",
        "dc": "http://purl.org/dc/elements/1.1/",
        "dcterms": "http://purl.org/dc/terms/",
        "xsi": "http://www.w3.org/2001/XMLSchema-instance",
    }
    for prefix, uri in namespaces.items():
        ElementTree.register_namespace(prefix, uri)
    with zipfile.ZipFile(document) as archive:
        entries = [(info, archive.read(info.filename)) for info in archive.infolist()]
    updates = {
        "word/header1.xml": (".//" + WORD + "t", header_title),
        "word/footer1.xml": (".//" + WORD + "t", footer_label + "　｜　"),
    }
    updated_entries = []
    dc_ns = "http://purl.org/dc/elements/1.1/"
    for info, content in entries:
        if info.filename in updates:
            root = ElementTree.fromstring(content)
            path, value = updates[info.filename]
            text_node = root.find(path)
            if text_node is None:
                raise ValueError(f"Word metadata part has no text node: {info.filename}")
            text_node.text = value
            content = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
        elif info.filename == "docProps/core.xml":
            root = ElementTree.fromstring(content)
            for tag, value in (("title", metadata_title), ("subject", subject)):
                text_node = root.find("{" + dc_ns + "}" + tag)
                if text_node is None:
                    raise ValueError(f"Word core properties are missing {tag}")
                text_node.text = value
            content = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
        updated_entries.append((info, content))
    temporary = document.with_suffix(".docx.metadata.tmp")
    with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
        for info, content in updated_entries:
            archive.writestr(info, content)
    temporary.replace(document)


def collect_cases(parsed: list[tuple[str, object]]) -> list[dict[str, str]]:
    result = []
    for kind, value in parsed:
        if kind != "table" or value[0][0] != "用例ID":
            continue
        for identifier, steps, metrics, acceptance in value[1:]:
            if not CASE_PATTERN.fullmatch(identifier):
                raise ValueError(f"Invalid test case identifier: {identifier}")
            prefix = identifier.split("-")[0]
            result.append({
                "case_id": identifier, "area": AREA_NAMES[prefix],
                "steps_conditions": steps, "metrics_evidence": metrics,
                "acceptance": acceptance,
                "scope": "条件专项" if prefix in {"APP", "DATA", "TRAIN", "OPT"} else "主线或适用硬件",
            })
    identifiers = [row["case_id"] for row in result]
    duplicates = [identifier for identifier, count in Counter(identifiers).items() if count > 1]
    if duplicates:
        raise ValueError(f"Duplicate case identifiers: {duplicates}")
    return result


def write_cases(definitions: list[dict[str, str]]) -> None:
    existing = {}
    fields = list(CASE_FIELDS)
    if CASES.exists():
        with CASES.open(encoding="utf-8-sig", newline="") as source:
            reader = csv.DictReader(source)
            fields.extend(field for field in reader.fieldnames or [] if field not in fields)
            for row in reader:
                identifier = row.get("case_id", "")
                if identifier in existing:
                    raise ValueError(f"Ledger has repeated case {identifier}; retain separate runs outside this template")
                existing[identifier] = row
    output = []
    for definition in definitions:
        row = {field: "" for field in fields}
        row.update(existing.pop(definition["case_id"], {}))
        row.update(definition)
        if not row.get("status"):
            row["status"] = "NOT_RUN"
        output.append(row)
    output.extend(existing.values())
    with CASES.open("w", encoding="utf-8-sig", newline="") as destination:
        writer = csv.DictWriter(destination, fieldnames=fields)
        writer.writeheader()
        writer.writerows(output)


def write_archive() -> None:
    with zipfile.ZipFile(ARCHIVE, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in TEMPLATES:
            content = (DIRECTORY / name).read_bytes()
            if name.endswith(".csv") and not content.startswith(b"\xef\xbb\xbf"):
                content = b"\xef\xbb\xbf" + content
            archive.writestr(name, content)


def validate(
    parsed: list[tuple[str, object]],
    definitions: list[dict[str, str]],
    document: Path = DOCUMENT,
) -> None:
    with zipfile.ZipFile(document) as archive:
        for name in archive.namelist():
            if name.endswith((".xml", ".rels")):
                ElementTree.fromstring(archive.read(name))
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    document_paragraphs = ["".join(node.text or "" for node in paragraph_node.iter(WORD + "t")) for paragraph_node in root.iter(WORD + "p")]
    text = "\n".join(document_paragraphs)
    normalized = re.sub(r"\s+", "", text)
    for kind, value in parsed:
        candidates = value if kind == "code" else ([value[1]] if kind == "heading" else [value])
        if kind == "table":
            candidates = [cell for row in value for cell in row]
        for candidate in candidates:
            if re.sub(r"\s+", "", plain(candidate)) not in normalized:
                raise ValueError(f"Markdown text missing from Word: {candidate[:80]}")
    tables = list(root.iter(WORD + "tbl"))
    if len(tables) != sum(kind == "table" for kind, value in parsed):
        raise ValueError("Markdown and Word table counts differ")
    for table_node in tables:
        counts = {len(row.findall(WORD + "tc")) for row in table_node.findall(WORD + "tr")}
        if len(counts) != 1:
            raise ValueError("Word table is not rectangular")
    for name in TEMPLATES:
        path = DIRECTORY / name
        if name.endswith(".csv"):
            with path.open(encoding="utf-8-sig", newline="") as source:
                rows = list(csv.reader(source))
            if not rows or any(len(row) != len(rows[0]) for row in rows):
                raise ValueError(f"CSV column counts differ: {name}")
        elif name.endswith(".json"):
            import json

            json.loads(path.read_text(encoding="utf-8"))
    with zipfile.ZipFile(ARCHIVE) as archive:
        if set(archive.namelist()) != set(TEMPLATES) or archive.testzip() is not None:
            raise ValueError("Template archive is incomplete or corrupt")
    print(f"Validated: {len(definitions)} cases, {len(tables)} tables, {len(text)} Word text characters")
    print("Case groups: " + ", ".join(f"{name}={count}" for name, count in sorted(Counter(row["case_id"].split("-")[0] for row in definitions).items())))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="Build and validate the project performance testing documents")
    parser.add_argument("--check", action="store_true", help="Validate existing outputs without updating them")
    parser.add_argument("--source", type=Path, default=SOURCE, help="Markdown source to render")
    parser.add_argument("--output", type=Path, help="DOCX output path")
    parser.add_argument("--report-only", action="store_true", help="Build only the requested DOCX without touching templates or the ledger")
    parser.add_argument("--header-title", default="次元星徽｜技术与性能参数测试方案")
    parser.add_argument("--metadata-title", default="次元星徽技术与性能参数测试方案")
    parser.add_argument("--subject", default="硬件、模型和整机测试")
    parser.add_argument("--footer-label", default="版本1.0 · 2026-12-16")
    parser.add_argument("--cover-line", action="append", help="Additional cover line; may be supplied more than once")
    arguments = parser.parse_args()
    document = arguments.output or arguments.source.with_suffix(".docx")
    parsed = blocks(arguments.source.read_text(encoding="utf-8"))
    definitions = collect_cases(parsed)
    if arguments.report_only:
        if not arguments.check:
            write_document(
                parsed,
                document,
                arguments.header_title,
                arguments.metadata_title,
                arguments.subject,
                arguments.footer_label,
                arguments.cover_line,
            )
        validate(parsed, definitions, document)
        print(f"Word: {document}")
        return 0
    if not arguments.check:
        write_document(
            parsed,
            document,
            arguments.header_title,
            arguments.metadata_title,
            arguments.subject,
            arguments.footer_label,
            arguments.cover_line,
        )
        write_cases(definitions)
        write_archive()
    validate(parsed, definitions, document)
    if not arguments.check:
        print(f"Word: {document}")
        print(f"Ledger: {CASES}")
        print(f"Templates: {ARCHIVE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
