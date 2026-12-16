"""Regressions for the signed lung layout after the final office round trip."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from lxml import etree
from reportgen.core.processors.lung_final import (
    _restore_guide_fonts,
    _restore_hla_grid,
    check_guideline_table,
)
from reportgen.core.processors.word_compat import check_word_package, normalize_word_package
from reportgen.core.qa_report import build_docx_qa_report
from reportgen.core.template_renderer import TemplateRenderer
from reportgen.models.report_data import ReportData

ROOT = Path(__file__).resolve().parents[2]
PANEL = "lung_588_pdl1"
TEMPLATE = ROOT / "panels" / PANEL / "templates" / f"{PANEL}_final_v2.docx"
MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"


def _bookmark(p, label, key, *, close=True):
    start = OxmlElement("w:bookmarkStart")
    start.set(qn("w:name"), label)
    start.set(qn("w:id"), key)
    p._p.append(start)
    p.add_run("保留内容")
    if close:
        end = OxmlElement("w:bookmarkEnd")
        end.set(qn("w:id"), key)
        p._p.append(end)


def _immutable_parts(path):
    with ZipFile(path) as z:
        return {k: hashlib.sha256(z.read(k)).hexdigest() for k in z.namelist()
                if k.endswith(".rels") or k.startswith("word/media/")}


def test_fields_and_visible_text_survive_compatibility_repair(tmp_path):
    doc = Document()
    doc.element.set(MC + "Ignorable", "w14 unknown")
    p = doc.add_paragraph("标题")
    style = p._p.get_or_add_pPr()
    for tag in ["rPr", "keepNext", "spacing"]:
        style.append(OxmlElement("w:" + tag))
    _bookmark(p, "_TocExample", "1", close=False)
    _bookmark(p, "_TocExample", "2")
    _bookmark(p, "_TocExample", "3")
    _bookmark(p, "TestOther", "4", close=False)
    instruction = OxmlElement("w:instrText")
    instruction.text = " PAGEREF _TocExample "
    p.add_run()._r.append(instruction)
    path = tmp_path / "synthetic.docx"
    doc.save(path)
    before = _immutable_parts(path)
    assert check_word_package(path)["errors"] == ["bookmarks", "property_order", "unbound_prefix"]
    data = ReportData()
    data.set_table("targeted_summary_rows", [])
    qa = build_docx_qa_report(output_file=str(path), project_type=PANEL, report_data=data)
    assert any(i["code"] == "WORD_PACKAGE_INVALID" and i["level"] == "error" for i in qa["issues"])

    normalize_word_package(path)
    assert check_word_package(path)["status"] == "PASS"
    result = Document(path)
    assert result.paragraphs[0].text == p.text
    assert result.element.get(MC + "Ignorable") == "w14"
    assert result.element.xpath(".//w:bookmarkStart/@w:id") == ["2", "4"]
    assert result.element.xpath(".//w:bookmarkEnd/@w:id") == ["2", "4"]
    assert result.element.xpath(".//w:instrText/text()") == [instruction.text]
    assert _immutable_parts(path) == before
    normalize_word_package(path)
    assert result.element.xml == Document(path).element.xml


def test_repair_does_not_silence_unknown_word_compatibility_choices(tmp_path):
    doc = Document()
    wrapper = etree.SubElement(doc.add_paragraph()._p, MC + "AlternateContent")
    etree.SubElement(wrapper, MC + "Choice", Requires="notDeclared")
    etree.SubElement(wrapper, MC + "Fallback")
    path = tmp_path / "unresolved.docx"
    doc.save(path)
    normalize_word_package(path)
    assert check_word_package(path)["errors"] == ["unbound_prefix"]


def test_drawing_ids_unique_across_headers_and_main_preserve_payload(tmp_path):
    doc = Document(TEMPLATE)
    main = doc.element.xpath(".//wp:docPr")[0]
    header = next(s.header for s in doc.sections if s.header._element.xpath(".//wp:docPr"))
    header._element.xpath(".//wp:docPr")[0].set("id", main.get("id"))
    path = tmp_path / "example.docx"
    doc.save(path)
    before = _immutable_parts(path)
    assert "drawing_id" in check_word_package(path)["errors"]
    normalize_word_package(path)
    assert "drawing_id" not in check_word_package(path)["errors"]
    assert _immutable_parts(path) == before


def test_hla_column_widths_restored_from_template_without_replacing_results():
    doc = Document(TEMPLATE)
    table = doc.tables[10]
    widths = table._tbl.xpath(".//w:gridCol/@w:w")
    table._tbl.xpath(".//w:gridCol")[2].set(qn("w:w"), "9")
    table.rows[1].cells[1].text = "保留输入"
    _restore_hla_grid(doc, Document(TEMPLATE))
    assert table._tbl.xpath(".//w:gridCol/@w:w") == widths
    assert table._tbl.xpath(".//w:tcW/@w:w") == widths * len(table.rows)
    assert table.rows[1].cells[1].text == "保留输入"


def test_office_style_collision_keeps_character_format_and_table_borders_separate(tmp_path):
    doc = Document()
    grid = doc.styles["Table Grid"]
    base = grid.base_style
    table = doc.add_table(rows=1, cols=1, style=grid)
    table.cell(0, 0).text = "测试"
    for style in [grid, base]:
        character = doc.styles.add_style("Text" + style.style_id, WD_STYLE_TYPE.CHARACTER)
        character.font.underline = True
        character.element.set(qn("w:styleId"), style.style_id)
    doc.add_paragraph().add_run("下划线").style = character
    path = tmp_path / "collision.docx"
    doc.save(path)
    assert check_word_package(path)["errors"] == ["style_id"]
    normalize_word_package(path)
    assert check_word_package(path)["status"] == "PASS"
    saved = Document(path)
    assert saved.tables[0].style.name == "Table Grid"
    assert saved.tables[0].style.base_style.name == base.name
    assert saved.tables[0].style.element.xpath(".//w:tblBorders/w:insideH/@w:val") == ["single"]
    assert saved.paragraphs[-1].runs[0].style.font.underline is True
    assert saved.paragraphs[-1].runs[0].style.style_id == base.style_id


def test_guide_retains_inherited_font_after_office_substitution():
    doc = Document(TEMPLATE)
    p = next(p for p in doc.paragraphs if p.text.startswith("检测结果仅对本次送检样本负责"))
    expected = p.text
    for run in p.runs:
        run.font.name = "宋体"
        run._r.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    unrelated = doc.add_paragraph(expected)
    unrelated.runs[0].font.name = "宋体"
    _restore_guide_fonts(doc, Document(TEMPLATE))
    assert p.text == expected
    for run in p.runs:
        if run.text.strip():
            assert run.font.name == "微软雅黑"
            assert run._r.xpath("./w:rPr/w:rFonts/@w:eastAsia") == ["微软雅黑"]
    assert unrelated.runs[0].font.name == "宋体"


def test_saved_guideline_table_rejects_missing_drugs_and_swapped_results(tmp_path):
    doc = Document()
    table = doc.add_table(rows=1, cols=4)
    labels = ["检测基因", "本癌种相关\n治疗药物", "临床提示", "检测结果"]
    for cell, label in zip(table.rows[0].cells, labels):
        cell.text = label
    rows = [
        dict(gene="DEMO1", drugs="A\nB", clinical_note="说明", result="示例结果一"),
        dict(gene="DEMO2", drugs="C", clinical_note="说明", result="示例结果二"),
    ]
    for row in rows:
        for cell, value in zip(table.add_row().cells, row.values()):
            cell.text = value
    assert check_guideline_table(doc, rows)["status"] == "PASS"
    table.cell(1, 1).text = "A"
    table.cell(2, 3).text = rows[0]["result"]
    path = tmp_path / "synthetic.docx"
    doc.save(path)
    data = ReportData()
    data.set_table("targeted_summary_rows", [])
    data.set_table("lung_guideline_drug_results", rows)
    qa = build_docx_qa_report(output_file=str(path), report_data=data)
    result = qa["checks"]["lung_guideline_table"]
    assert result["status"] == "FAIL" and result["mismatched_rows"] == [1, 2]
    assert "示例结果" not in str(result)
    assert any(i["code"] == "LUNG_GUIDELINE_TABLE_MISMATCH" for i in qa["issues"])


def test_cached_toc_uses_gene_section_heading_and_its_printed_footer(tmp_path, monkeypatch):
    renderer = TemplateRenderer(log_level="ERROR")
    path = tmp_path / "template.docx"
    Document().save(path)
    pages = [
        "目录\n第一部分\n参考文献", "患者信息\n检测内容\n1",
        "5. 检测结果说明\n详见基因变异说明\n12",
        "第三部分\n 1.  基因变异解析 \n13",
        "基因变异说明：\n14",
    ]

    def render(_source, pdf, **kwargs):
        pdf.touch()
        return True

    def read(cmd, **kwargs):
        assert cmd[0] in ("pdfinfo", "pdftotext")
        value = f"Pages: {len(pages)}" if cmd[0] == "pdfinfo" else "\f".join(pages)
        return SimpleNamespace(stdout=value)

    monkeypatch.setattr("reportgen.utils.uno_pdf.convert_docx_to_pdf_via_listener", render)
    monkeypatch.setattr(subprocess, "run", read)
    options = dict(file_path=str(path), soffice="office", pdftotext="pdftotext", pdfinfo="pdfinfo")
    numbers = renderer._detect_toc_page_numbers_from_pdf_layout(**options)
    assert numbers["检测结果说明"] == 12
    assert numbers["基因变异解析"] == 13
    pages[2:] = ["5. 检测结果说明\n12"]
    assert "基因变异解析" not in renderer._detect_toc_page_numbers_from_pdf_layout(**options)
