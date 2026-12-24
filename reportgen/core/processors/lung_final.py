"""Word-only corrections for the lung final layout. No edits to the signed template."""

from __future__ import annotations

import hashlib
import re
from copy import deepcopy
from io import BytesIO
from pathlib import Path

from docx import Document
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.oxml.ns import qn
from docx.shared import Pt
from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.text.run import Run

_BRANDS = "上表涉及的已上市的药物名称及对应的商品名称"
_PDL1_TITLE = "综合分析结果："


def _text(element):
    return "".join(t.text or "" for t in element.iter(qn("w:t")))


def _pdl1_boxes(doc):
    # Word and the VML fallback have independent paragraphs. A body-level
    # paragraph search either misses both or concatenates both copies.
    for box in doc.element.iter(qn("w:txbxContent")):
        paragraphs = list(box.findall(qn("w:p")))
        if any(_text(p).strip().startswith(_PDL1_TITLE) for p in paragraphs):
            yield box, paragraphs


def clean_pdl1_boxes(doc):
    """Remove the legacy second paragraph only from this dedicated shape."""
    boxes = list(_pdl1_boxes(doc))
    if not boxes:
        raise ValueError("缺少 PD-L1 综合分析提示框。")
    for box, paragraphs in boxes:
        for p in paragraphs:
            text = re.sub(r"\s+", "", _text(p))
            if text.startswith("根据该样本PD-L1表达检测结果"):
                box.remove(p)


def check_pdl1_boxes(doc, expected):
    """Check the saved document, including unselected compatibility branches."""
    def compact(text):
        return re.sub(r"\s+", "", text)

    wanted = compact(_PDL1_TITLE + str(expected or ""))
    valid = bool(expected and str(expected).strip())
    branches = []
    for box in doc.element.iter(qn("w:txbxContent")):
        actual = compact(_text(box))
        if not any(x in actual for x in (_PDL1_TITLE, "根据该样本PD-L1表达检测结果", "匹配度可能")):
            continue
        branch = "fallback" if any(a.tag.endswith("}Fallback") for a in box.iterancestors()) else "main"
        branches.append(branch)
        valid &= actual == wanted
    valid &= sorted(branches) == ["fallback", "main"]
    return {"status": "PASS" if valid else "FAIL", "branches": branches}


def check_guideline_table(doc, rows):
    """Compare the downloaded table with this panel's ordered source rows."""
    def compact(value):
        return re.sub(r"\s+", "", str(value or ""))

    header = ["检测基因", "本癌种相关治疗药物", "临床提示", "检测结果"]
    tables = [
        t for t in doc.tables
        if t.rows and [compact(c.text) for c in t.rows[0].cells] == header
    ]
    if len(tables) != 1:
        return {"status": "FAIL", "table_count": len(tables)}
    actual = tables[0].rows[1:]
    fields = ("gene", "drugs", "clinical_note", "result")
    # Keep patient results out of QA diagnostics.
    mismatched = [
        index for index, (row, expected) in enumerate(zip(actual, rows), start=1)
        if [compact(c.text) for c in row.cells] != [compact(expected[k]) for k in fields]
    ]
    valid = len(rows) == len(actual) and not mismatched
    return {"status": "PASS" if valid else "FAIL", "expected_rows": len(rows),
            "actual_rows": len(actual), "mismatched_rows": mismatched}


def _letter_underlines(doc):
    """Style spans by sentence offsets after field refresh split/coalesced runs."""
    for box in doc.element.iter(qn("w:txbxContent")):
        if "尊敬的" not in _text(box):
            continue
        for element in box.findall(qn("w:p")):
            p = Paragraph(element, doc)
            text = p.text.strip()
            match = re.match(r"^\s*尊敬的\s*(.+?)\s*(?:先生|女士)\s*[：:]", p.text)
            if not match:
                match = re.match(r"^\s*感谢您选择本机构.*?定制的\s*(.+?)\s*检测项目", p.text)
            if not match and not text.startswith("您好"):
                continue
            start, end = match.span(1) if match else (0, 0)
            offset = 0
            for run in p.runs:
                value = run.text
                left, right = max(0, start - offset), min(len(value), end - offset)
                offset += len(value)
                if right <= left:
                    run.underline = False
                    continue
                for part, underline in ((value[:left], False), (value[left:right], True),
                                        (value[right:], False)):
                    if part:
                        copy = deepcopy(run._r)
                        run._r.addprevious(copy)
                        segment = Run(copy, p)
                        segment.text = part
                        segment.underline = underline
                element.remove(run._r)


_RUN_PATHS = "./w:r|./w:hyperlink/w:r|./w:ins/w:r|./w:smartTag/w:r"


def _run_flags(run_el):
    rpr = run_el.find(qn("w:rPr"))
    bold = rpr is not None and rpr.find(qn("w:b")) is not None and (
        rpr.find(qn("w:b")).get(qn("w:val")) not in {"0", "false"})
    underline = None
    if rpr is not None and rpr.find(qn("w:u")) is not None:
        value = rpr.find(qn("w:u")).get(qn("w:val")) or "single"
        underline = None if value == "none" else value
    return bold, underline


def _paragraph_chars(p_el):
    runs = [(r, "".join(t.text or "" for t in r.findall(qn("w:t")))) for r in p_el.xpath(_RUN_PATHS)]
    runs = [(r, text) for r, text in runs if text]
    flags = [_run_flags(r) for r, text in runs for _ in text]
    return runs, "".join(text for _, text in runs), flags


def _set_flags(run_el, bold, underline):
    rpr = run_el.find(qn("w:rPr"))
    if rpr is None:
        rpr = run_el.makeelement(qn("w:rPr"), {})
        run_el.insert(0, rpr)
    for tag in ("w:b", "w:bCs", "w:u"):
        for old in rpr.findall(qn(tag)):
            rpr.remove(old)
    anchor = rpr.find(qn("w:rFonts")) if rpr.find(qn("w:rFonts")) is not None else rpr.find(qn("w:rStyle"))
    position = list(rpr).index(anchor) + 1 if anchor is not None else 0
    if bold:
        rpr.insert(position, rpr.makeelement(qn("w:bCs"), {}))
        rpr.insert(position, rpr.makeelement(qn("w:b"), {}))
    if underline:
        rpr.append(rpr.makeelement(qn("w:u"), {qn("w:val"): underline}))


def _restore_template_emphasis(doc, template):
    """Give static template text back its bold/underline after generic cleanup.

    The shared post-processors remove every template underline and bold CRC
    brand cells; this template is the report group's own final, so its static
    emphasis is authoritative. Static paragraphs are matched by full text,
    placeholder paragraphs by the static label before the first tag.
    Texts the template formats in more than one way, or that the report shows
    more often than the template (so some copies are generated, e.g. gene
    links), are left alone.
    """
    from collections import Counter

    full, prefix = {}, {}
    template_counts = Counter()
    for p_el in template.element.body.iter(qn("w:p")):
        _, text, flags = _paragraph_chars(p_el)
        template_counts[text] += 1
        cut = min((i for i in (text.find("{{"), text.find("{%")) if i >= 0), default=-1)
        key, target = (text, full) if cut < 0 else (text[:cut], prefix)
        if len(key.strip()) < 2:
            continue
        flags = flags[:len(key)]
        target[key] = flags if target.get(key, flags) == flags else None
    prefixes = sorted((k for k, v in prefix.items() if v), key=len, reverse=True)
    paragraphs = [(p_el, *_paragraph_chars(p_el)) for p_el in doc.element.body.iter(qn("w:p"))]
    report_counts = Counter(text for _, _, text, _ in paragraphs)
    restored = 0
    for p_el, runs, text, current in paragraphs:
        wanted = full.get(text)
        if wanted and report_counts[text] > template_counts[text]:
            continue
        if wanted is None and text not in full:
            match = next((k for k in prefixes if text.startswith(k)), None)
            wanted = prefix[match] if match else None
        if not wanted or current[:len(wanted)] == wanted:
            continue
        # Split only plain text runs; a run carrying breaks/tabs/fields is left as is.
        simple = {qn("w:rPr"), qn("w:t")}
        span, plain = 0, True
        for run_el, value in runs:
            if span < len(wanted) and any(child.tag not in simple for child in run_el):
                plain = False
            span += len(value)
        if not plain:
            continue
        offset = 0
        for run_el, value in runs:
            start, offset = offset, offset + len(value)
            if start >= len(wanted):
                break
            cuts = [0] + [i for i in range(1, len(value))
                          if start + i <= len(wanted) and (
                              start + i == len(wanted)
                              or wanted[start + i] != wanted[start + i - 1])] + [len(value)]
            for left, right in zip(cuts, cuts[1:]):
                piece = deepcopy(run_el)
                for t in piece.findall(qn("w:t"))[1:]:
                    piece.remove(t)
                node = piece.find(qn("w:t"))
                node.text = value[left:right]
                node.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
                if start + left < len(wanted):
                    _set_flags(piece, *wanted[start + left])
                run_el.addprevious(piece)
            run_el.getparent().remove(run_el)
        restored += 1
    return restored


def _section_22(doc):
    inside = False
    for element in doc.element.body:
        if element.tag == qn("w:p"):
            text = Paragraph(element, doc).text.strip()
            if inside and re.match(r"2[.．]\d+", text):
                break
            if re.match(r"2[.．]2\s*其它潜在获益上市药物", text):
                inside = True
        elif inside and element.tag == qn("w:tbl"):
            table = Table(element, doc)
            if [c.text.strip() for c in table.rows[0].cells] == ["药物名称", "相关基因", "药物介绍"]:
                return table
    raise ValueError("未定位到 2.2 潜在获益药物表，无法核对重复行。")


def _drug_tokens(text):
    # Match complete names, never substrings of a different antibody/conjugate.
    tokens = re.findall(r"[\u4e00-\u9fff]+|[A-Za-z][A-Za-z0-9-]*", text)
    return {word.casefold().removeprefix("盐酸") for word in tokens if len(word) > 1}


def remove_repeated_drugs(doc, context):
    table = _section_22(doc)
    displayed = set()
    for row in context.get("targeted_summary_rows") or []:
        for field in ("benefit_drugs", "caution_drugs"):
            displayed.update(_drug_tokens(str(row.get(field + "_full") or row.get(field) or "")))
    # Only the immune hint column is relevant. Guideline text and the later
    # PD-L1 drug reference table cannot remove a row from 2.2.
    for earlier in doc.tables:
        if earlier._tbl is table._tbl:
            break
        if earlier.rows and earlier.rows[0].cells[-1].text.strip() == "用药提示":
            for row in earlier.rows[1:]:
                text = row.cells[-1].text.replace("：", "\n").split("\n")
                for line in text:
                    displayed.update(_drug_tokens(line))
    removed = []
    for row in list(table.rows)[1:]:
        name = row.cells[0].text
        aliases = _drug_tokens(name.split("[")[0]) - {"hydrochloride"}
        if displayed & aliases:
            removed.append(name.splitlines()[0])
            table._tbl.remove(row._tr)
    if len(table.rows) == 1:
        cells = table.add_row().cells
        cells[0].merge(cells[-1]).text = "本节所列药物已在前文展示。"
    return removed


def _cover_fields(doc):
    for p in doc.paragraphs[:32]:
        label, _, value = p.text.partition("：")
        if re.sub(r"\s", "", label) in {"姓名", "报告编号", "送检日期", "报告日期"}:
            yield p, label + "：", value.strip()


_DRUG_TABLES = (
    ("targeted_summary_rows", "targeted_drug_tips", "基因突变位点潜在获益靶向药物"),
    ("variants_2_1", "variants_2_1", "基因名称基因突变信息靶向药物信息"),
)
_CONTEXT_SUFFIX = re.compile(r"\n(【[^【】\n\r]+(?:未明确|未提供)】)(?=\n|$)")


def _drug_rows_and_notes(rows):
    """Only detach clinical conditions with an unambiguous site. Keep review markers."""
    visible = []
    notes = {}
    for source in rows:
        row = dict(source)
        visible.append(row)
        gene = str(row.get("gene") or "").strip()
        site = re.sub(r"\s+", "", row.get("variant_site") or row.get("locus") or "")
        if not gene or not site or site in ("--", "-", "未见突变"):
            continue
        for field in ("benefit_drugs", "caution_drugs"):
            value = row.get(field)
            if not isinstance(value, str):
                continue
            matches = _CONTEXT_SUFFIX.findall(value)
            if not matches:
                continue
            row[field] = _CONTEXT_SUFFIX.sub("", value)
            for notice in matches:
                notes.setdefault(notice, {})[f"{gene} {site}"] = None
    return visible, [
        "用药条件待核对　" + "、".join(sites) + "　" + notice for notice, sites in notes.items()
    ]


def drug_table_context(context):
    result = dict(context)
    for source, loop, _ in _DRUG_TABLES:
        if source in context:
            result[loop], _notes = _drug_rows_and_notes(context[source] or [])
    return result


def _drug_note_targets(doc, context):
    for source, _, header in _DRUG_TABLES:
        _, notes = _drug_rows_and_notes(context.get(source) or [])
        if not notes:
            continue
        tables = [
            table for table in doc.tables
            if table.rows and re.sub(r"\s+", "", _text(table.rows[0]._tr)).startswith(header)
        ]
        yield tables[0] if len(tables) == 1 else None, notes


def _place_drug_notes(doc, context):
    for table, notes in _drug_note_targets(doc, context):
        if table is None:
            raise ValueError("无法定位用药条件提示所对应的表格")
        anchor = table._tbl
        for p in table.rows[-1]._tr.iter(qn("w:p")):
            Paragraph(p, table).paragraph_format.keep_with_next = True
        for i, text in enumerate(notes):
            paragraph = doc.add_paragraph()
            anchor.addnext(paragraph._p)
            anchor = paragraph._p
            fmt = paragraph.paragraph_format
            fmt.keep_with_next = i < len(notes) - 1
            fmt.keep_together = True
            fmt.space_before = Pt(3)
            fmt.space_after = Pt(3)
            run = paragraph.add_run(text)
            run.font.size = Pt(9)
            run.bold = True


def check_drug_notes(doc, context):
    """A misplaced or lost condition must block the report even after Word field refresh."""
    def compact(text):
        return re.sub(r"\s+", "", text)

    expected = verified = 0
    for table, notes in _drug_note_targets(doc, context):
        expected += len(notes)
        if table is None:
            continue
        node = table._tbl.getnext()
        for note in notes:
            if node is None or node.tag != qn("w:p") or compact(_text(node)) != compact(note):
                break
            verified += 1
            node = node.getnext()
    return {
        "status": "PASS" if verified == expected else "FAIL",
        "expected": expected,
        "verified": verified,
    }


def prepare_layout(doc, context):
    clean_pdl1_boxes(doc)
    for p in doc.paragraphs:
        if p.text.strip() == "第二部分：检测结果":
            p.paragraph_format.page_break_before = True
            p.paragraph_format.keep_with_next = True
    remove_repeated_drugs(doc, context)
    _place_drug_notes(doc, context)
    # Fixed tab stops, rather than spaces proportional to the length of a name.
    for p, label, value in _cover_fields(doc):
        fmt = p.paragraph_format
        fmt.tab_stops.clear_all()
        fmt.tab_stops.add_tab_stop(Pt(130))
        fmt.tab_stops.add_tab_stop(Pt(240), WD_TAB_ALIGNMENT.CENTER)
        fmt.tab_stops.add_tab_stop(Pt(350), WD_TAB_ALIGNMENT.RIGHT)
        fmt.keep_together = True
        fmt.keep_with_next = not label.startswith("报告日期")
        p.clear()
        for fragment in (label, "\t", "\t" + value + "\t"):
            run = p.add_run(fragment)
            run.bold = fragment == label
            run.font.size = Pt(12)
            run.font.name = "微软雅黑"
            run._r.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")


def _body_watermark(doc, template_path):
    """Reuse the single vetted monochrome mark from the same panel's layout."""
    source = Path(template_path).with_name("lung_588_pdl1_golden_template_v0.docx")
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != (
        "fc332c13a0e31b8372d984c7e97829d42ace615aa01df7285bee80082afee81f"
    ):
        raise ValueError("588 水印来源模板已变更，请核对图样。")
    original = Document(BytesIO(raw))
    for section in original.sections:
        header = section.header
        drawings = header._element.xpath(
            './/w:drawing[.//wp:docPr[starts-with(@name,"WordPictureWatermark")]]'
        )
        if drawings:
            drawing = deepcopy(drawings[0])
            blip = drawing.xpath(".//a:blip")[0]
            image = header.part.related_parts[blip.get(qn("r:embed"))].blob
            break
    else:
        raise ValueError("未找到 588 模板的单色水印。")
    anchor = drawing.xpath(".//wp:anchor")[0]
    anchor.set("behindDoc", "1")
    anchor.set("relativeHeight", "0")
    for section in doc.sections:
        header = section.header
        if header.is_linked_to_previous:
            continue
        if "科技服务人类健康" not in "".join(header._element.xpath(".//w:t/text()")):
            continue
        if header._element.xpath('.//wp:docPr[starts-with(@name,"WordPictureWatermark")]'):
            continue
        rid, _ = header.part.get_or_add_image(BytesIO(image))
        blip.set(qn("r:embed"), rid)
        drawing.xpath(".//wp:docPr")[0].set("id", str(header.part.next_id))
        header.paragraphs[0].add_run()._r.append(deepcopy(drawing))


def _restore_guide_fonts(doc, template):
    """Keep the static reading guide in the template font after field refresh."""
    def guide(document):
        active = False
        for p in document.paragraphs:
            text = re.sub(r"\s+", "", p.text)
            if text == "致您的一封信":
                break
            if text == "报告导读":
                active = True
            elif active and text:
                yield text, p

    originals = dict(guide(template))
    for text, paragraph in guide(doc):
        source = originals.get(text)
        if source is None:
            continue
        # Only restore a uniform font on unchanged paragraphs. Use the
        # template's paragraph style for any inherited East Asian face.
        fonts = source.style.element.xpath("./w:rPr/w:rFonts/@w:eastAsia")
        faces = {
            (r.font.name, next(iter(r._r.xpath("./w:rPr/w:rFonts/@w:eastAsia")), next(iter(fonts), None)))
            for r in source.runs if r.text.strip()
        }
        if len(faces) != 1:
            continue
        latin, east_asian = faces.pop()
        if not latin or not east_asian:
            continue
        for run in paragraph.runs:
            if run.text.strip():
                run.font.name = latin
                run._r.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), east_asian)


def _restore_hla_grid(doc, template):
    """Restore the signed grid after office conversion rounds column widths."""
    def table(document):
        for candidate in document.tables:
            if candidate.rows and [c.text.strip() for c in candidate.rows[0].cells] == [
                "分类", "分型结果", "杂合性状态", "综合评估",
            ]:
                return candidate
        raise ValueError("未找到 HLA-I 综合评估表。")

    original = table(template)
    target = table(doc)
    widths = original._tbl.xpath("./w:tblGrid/w:gridCol/@w:w")
    grid = target._tbl.xpath("./w:tblGrid/w:gridCol")
    if len(widths) != 4 or len(grid) != len(widths):
        raise ValueError("HLA-I 表格列数与模板不一致。")
    for column, width in zip(grid, widths):
        column.set(qn("w:w"), width)
    for row in target.rows:
        cells = row._tr.tc_lst
        if len(cells) != len(widths):
            raise ValueError("HLA-I 表格行结构与模板不一致。")
        for cell, width in zip(cells, widths):
            tc_width = cell.get_or_add_tcPr().get_or_add_tcW()
            tc_width.set(qn("w:type"), "dxa")
            tc_width.set(qn("w:w"), width)


def citation_texts_in_order(doc, heading):
    """Include trial identifiers in drug/trial tables, before the main bibliography only."""
    for element in doc.element.body:
        if element is heading._p:
            break
        if element.tag == qn("w:p"):
            yield Paragraph(element, doc).text
        if element.tag != qn("w:tbl"):
            continue
        headers = "".join(_text(r) for r in element.findall(qn("w:tr"))[:2])
        if not re.search("临床试验|试验编号|登记号|相关药物|试验药物", headers):
            continue
        for cell in element.iter(qn("w:tc")):
            # Numbers in genotype or dosage columns are not PMID identifiers.
            text = _text(cell)
            yield text
            for key in re.findall(
                r"(?<![a-zA-Z0-9])(?:NCT|ChiCTR|CTR)\d+\b", text, re.I
            ):
                yield f"[{key}]"


def _number_bibliography(doc):
    """Give every entry, including the first and overflow entries, one fresh Word list."""
    from docx.oxml import OxmlElement

    from reportgen.docx_sections import find_reference_section_bounds

    paragraphs = doc.paragraphs
    start, end = find_reference_section_bounds(paragraphs)
    if start is None:
        return
    entries = [p for p in paragraphs[start + 1 : end] if p.text.strip()]
    if not entries or not re.match(
        r"(?:PMID|NCT|CTR|ChiCTR)", entries[0].text.strip(), re.I
    ):
        return
    numbering = doc.part.numbering_part.element
    abstract_id = 1 + max(
        (
            int(n.get(qn("w:abstractNumId")))
            for n in numbering.findall(qn("w:abstractNum"))
        ),
        default=-1,
    )
    abstract = OxmlElement("w:abstractNum")
    abstract.set(qn("w:abstractNumId"), str(abstract_id))
    level = OxmlElement("w:lvl")
    level.set(qn("w:ilvl"), "0")
    for key, value in (
        ("start", "1"),
        ("numFmt", "decimal"),
        ("suff", "space"),
        ("lvlText", "%1."),
        ("lvlJc", "left"),
    ):
        tag = OxmlElement("w:" + key)
        tag.set(qn("w:val"), value)
        level.append(tag)
    abstract.append(level)
    numbering.insert_element_before(abstract, "w:num", "w:numIdMacAtCleanup")
    num = numbering.add_num(abstract_id)
    for para in entries:
        props = para._p.get_or_add_pPr().get_or_add_numPr()
        props.get_or_add_ilvl().val = 0
        props.get_or_add_numId().val = num.numId
        para.paragraph_format.left_indent = Pt(0)
        para.paragraph_format.first_line_indent = Pt(0)


def _apply_span(p, start, end, style):
    """Style only the designated text, including after Word splits runs."""
    offset = 0
    for run in p.runs:
        text = run.text
        left, right = max(0, start - offset), min(len(text), end - offset)
        offset += len(text)
        if left >= right:
            continue
        if left == 0 and right == len(text):
            style(run)
            continue
        for part, marked in ((text[:left], False), (text[left:right], True), (text[right:], False)):
            if part:
                fragment = Run(deepcopy(run._r), p)
                run._r.addprevious(fragment._r)
                fragment.text = part
                if marked:
                    style(fragment)
        p._p.remove(run._r)


def color_immune_result(cell, is_detected, color):
    """A sequence hit and pending copy-number evidence can share a single Word run."""
    from docx.shared import RGBColor

    def mark(run):
        run.font.color.rgb = color

    for p in cell.paragraphs:
        for run in p.runs:
            run.font.color.rgb = RGBColor(0, 0, 0)
            run.font.underline = False
        for line in re.finditer(r"[^\r\n]+", p.text):
            text = line.group()
            if is_detected(text) and not any(s in text for s in ("待复核", "无法判定", "未提供", "未见")):
                _apply_span(p, *line.span(), mark)


def _chemo_table_style(doc):
    from docx.shared import RGBColor

    def conclusion(run):
        run.font.color.rgb = RGBColor.from_string("0000FF")

    def exponent(run):
        run.font.superscript = True

    for table in doc.tables:
        rows = table._tbl.findall(qn("w:tr"))
        if len(rows) < 2:
            continue
        header = re.sub(r"\s+", "", _text(rows[0]))
        if "检测位点等级检测结果用药提示" in header:
            for node in rows[-1].iter(qn("w:p")):
                p = Paragraph(node, table)
                start = p.text.find("提示您在接受")
                if start >= 0 and p.text.startswith("结果解析"):
                    _apply_span(p, start, len(p.text), conclusion)
        elif header == "化疗方案用法用量":
            for row in rows[1:]:
                for node in row.iter(qn("w:p")):
                    p = Paragraph(node, table)
                    for match in re.finditer(r"(?<=m)2(?=[.·)）])", p.text):
                        _apply_span(p, *match.span(), exponent)
        elif header.startswith("化疗药物检测基因有效性预测"):
            names = [row.find(qn("w:tc")) for row in rows[1:]]
            # 4.2 的方案有英文缩写，4.1 药物评估表仍使用原样式。
            if not any(re.match(r"^[A-Z]+[（(]", _text(c).strip()) for c in names if c is not None):
                continue
            for cell in names:
                if cell is None:
                    continue
                combined = bool(re.search(r"[+＋]", _text(cell)))
                for run in cell.iter(qn("w:r")):
                    Run(run, table).bold = combined


def _feedback_layout(doc):
    """Restore the 12-17 display after office's numbering and character-style changes."""
    from docx.shared import RGBColor

    _chemo_table_style(doc)
    paragraphs = doc.paragraphs
    note = next(
        (p for p in paragraphs if p.text.strip().startswith("*详细的化疗基因")), None
    )
    in_part3 = False
    has_drug_text = False
    for p in paragraphs:
        text = p.text.strip()
        if text.startswith("化疗药物小结："):
            label, _, rest = p.text.partition("：")
            p.clear()
            run = p.add_run(label)
            run.bold = True
            run.font.size = Pt(10.5)
            run.font.color.rgb = RGBColor.from_string("0000FF")
            value = p.add_run("：" + rest)
            value.bold = False
            value.font.size = Pt(11)
            for segment in (run, value):
                segment.font.name = "微软雅黑"
                segment._r.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
        if note is not None and text.startswith("4.2 ") and "化疗药物" in text:
            prev = p._p.getprevious()
            if (
                prev is not None
                and prev.tag == qn("w:tbl")
                and "有效性预测" in _text(prev)
            ):
                p._p.addprevious(deepcopy(note._p))
        if re.fullmatch(
            r"(?:4\.化疗药物相关检测结果|4\.3\s*临床常用化疗药物评估及解析|5\.\s*检测结果说明)",
            text,
        ):
            p.paragraph_format.page_break_before = True
            p.paragraph_format.keep_with_next = True
        if text.startswith("检测者：") and "审核者" in text:
            for run in p.runs:
                if any(
                    label in run.text for label in ("检测", "审核", "报告日期", "者：")
                ):
                    run.bold = True
        if text.startswith("第三部分：基因变异"):
            in_part3 = True
        if text.startswith("第四部分："):
            in_part3 = False
        if not in_part3:
            continue
        if text == "药物疗效临床解析：":
            has_drug_text = True
        if text.startswith("3. 阅读说明") and has_drug_text:
            # 有完整的药物解析时，阅读说明另起一页。仅含缺项提示的短稿保持紧凑。
            p.paragraph_format.page_break_before = True
        if text.startswith(("3. 阅读说明", "3.1 文中", "3.2 文中")):
            p.paragraph_format.first_line_indent = Pt(0)
            p.paragraph_format.left_indent = Pt(0)
        if text in {
            "基因变异解析",
            "靶向/免疫药物用药提示解析",
            "潜在获益靶向/免疫药物解析",
            "潜在负相关靶向/免疫药物解析",
            "基因简介：",
            "基因变异说明：",
            "基因变异解析：",
            "药物疗效临床解析：",
            "基因变异与药物关联分析：",
        } or text.startswith("在本次检测范围内"):
            p.paragraph_format.keep_with_next = True
        if text.startswith("3. 阅读说明"):
            in_part3 = False
        if not text and not p._p.xpath(
            ".//w:br|.//w:sectPr|.//w:drawing|.//w:bookmarkStart|.//w:fldChar|.//w:pict"
        ):
            p._p.getparent().remove(p._p)
    _number_bibliography(doc)


def finish_layout(path, renderer, template_path):
    doc = Document(path)
    template = Document(template_path)
    # First, so the deliberate restyles below (letter, cover, brands) still win.
    _restore_template_emphasis(doc, template)
    _letter_underlines(doc)
    _body_watermark(doc, template_path)
    _restore_guide_fonts(doc, template)
    _restore_hla_grid(doc, template)
    _feedback_layout(doc)
    for p, label, value in _cover_fields(doc):
        # LibreOffice splits tabs and Chinese names into separate runs.
        p.clear()
        for fragment, underline in ((label, False), ("\t", False), ("\t" + value + "\t", True)):
            run = p.add_run(fragment)
            run.bold = fragment == label
            run.font.size = Pt(12)
            renderer._set_run_font_name(run, "微软雅黑")
            if underline:
                run.underline = True
    for p in doc.paragraphs:
        if not any(s in p.text for s in (_BRANDS, "上表涉及的药物名称及对应的商品名或别名")) or "：" not in p.text:
            continue
        label, _, drugs = p.text.partition("：")
        if not drugs:
            continue
        label = re.sub(r"^(\d+)[.．]\s*", r"\1. ", label)  # 报告组终稿写“2. 上表…”
        size = next((r.font.size for r in p.runs if r.font.size), Pt(9))
        p.clear()
        for text, bold in ((label + "：", False), (drugs, True)):
            run = p.add_run(text)
            run.bold = bold
            run.font.size = size
            renderer._set_run_font_name(run, "微软雅黑")
    doc.save(path)
