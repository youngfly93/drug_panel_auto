"""Replace historical page numbers and case-specific headings in draft Word reports."""
import re
from copy import deepcopy

from docx.enum.text import WD_TAB_ALIGNMENT, WD_TAB_LEADER
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph


def _text(element):
    return "".join(n.text or "" for n in element.iter(qn("w:t"))).strip()


def install_review_toc(doc):
    """Keep the existing front-matter section and reference actual surviving headings."""
    body = doc.element.body
    nodes = list(body)
    info = next(i for i, x in enumerate(nodes) if x.tag == qn("w:tbl") and "patient_name" in _text(x))
    first = info - 2
    if "第一部分" not in _text(nodes[first]):
        raise ValueError("Cannot identify the beginning of Part 1")
    titles = [i for i in range(first) if re.sub(r"\s+", "", _text(nodes[i])) == "目录"]
    if titles:
        start = titles[-1]
    else:
        start = max(i for i in range(first) if "第一部分" in _text(nodes[i]) and len(_text(nodes[i])) > 80)
    sections = [section for node in nodes[start:first] for section in node.iter(qn("w:sectPr"))]
    if not sections:
        raise ValueError("Missing TOC section boundary")
    # A former multi-page cached TOC can contain several sections. Preserve the
    # final page-format transition into the body, not surplus cached pages.
    boundary = deepcopy(sections[-1])
    for old in nodes[start:first]:
        body.remove(old)
    heading = Paragraph(nodes[first], doc)
    title = heading.insert_paragraph_before("目 录")
    title.paragraph_format.space_before = Pt(42)
    title.paragraph_format.space_after = Pt(28)
    title.runs[0].font.size = Pt(22)
    title.runs[0].bold = True
    title.runs[0].font.color.rgb = RGBColor.from_string("008F9A")
    targets = []
    for idx, node in enumerate(nodes[first:], first):
        if node.tag != qn("w:p"):
            continue
        text = _text(node)
        if idx == first:
            text = text[text.rfind("第一部分"):]
        if len(text) <= 60 and re.match(r"^第[一二三四五六七八九十]+部分", text):
            targets.append((node, text))
    if len(targets) < 3:
        raise ValueError("Expected at least three section headings")
    bookmark_id = 1 + max([int(e.get(qn("w:id"))) for e in body.iter(qn("w:bookmarkStart"))
                           if (e.get(qn("w:id")) or "").isdigit()] or [0])
    for index, (node, text) in enumerate(targets):
        key = f"_ReportGenToc_Draft{index+1}"
        marker = OxmlElement("w:bookmarkStart")
        marker.set(qn("w:name"), key)
        marker.set(qn("w:id"), str(bookmark_id + index))
        node.insert(1 if node.find(qn("w:pPr")) is not None else 0, marker)
        end = OxmlElement("w:bookmarkEnd")
        end.set(qn("w:id"), str(bookmark_id + index))
        node.append(end)
        line = heading.insert_paragraph_before()
        line.paragraph_format.tab_stops.add_tab_stop(Cm(14.3), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
        line.paragraph_format.space_after = Pt(14)
        run = line.add_run(text)
        run.bold = True
        run.font.size = Pt(13)
        run.font.color.rgb = RGBColor.from_string("006B76")
        line.add_run().add_tab()
        for kind in ["begin", "instr", "separate", "end"]:
            item = OxmlElement("w:instrText" if kind == "instr" else "w:fldChar")
            if kind == "instr":
                item.set(qn("xml:space"), "preserve")
                item.text = f" PAGEREF {key} \\h "
            else:
                item.set(qn("w:fldCharType"), kind)
            if kind == "begin":
                item.set(qn("w:dirty"), "true")
            line.add_run()._r.append(item)
            if kind == "separate":
                line.add_run("—")
    heading.insert_paragraph_before()._p.get_or_add_pPr().append(boundary)
    settings = doc.settings.element
    update = settings.find(qn("w:updateFields"))
    if update is None:
        update = OxmlElement("w:updateFields")
        settings.append(update)
    update.set(qn("w:val"), "true")
