"""Regressions for the signed lung layout after the final office round trip."""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import yaml
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.enum.table import WD_ROW_HEIGHT_RULE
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


def test_feedback_chemo_numbering_and_trial_table_references(tmp_path):
    from reportgen.core.processors.lung_final import _feedback_layout
    from reportgen.core.template_renderer import TemplateRenderer

    doc = Document()
    doc.add_paragraph("化疗药物小结： 经分析，未形成可优先选择的化疗方案。")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "有效性预测"
    doc.add_paragraph("4.2 国内大型三甲医院常用的非小细胞肺癌化疗药物及化疗方案评估")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "有效性预测"
    doc.add_paragraph("*详细的化疗基因多态性检测结果和药物信息请参见下文")
    doc.add_paragraph("5. 检测结果说明")
    doc.add_paragraph("第三部分：基因变异及相应靶向/免疫药物解析")
    doc.add_paragraph("参见文献[12345678]。")
    doc.add_paragraph("")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "临床试验"
    table.cell(1, 0).text = "NCT01234567"
    table.cell(1, 1).text = "[12345678，CTR20234567]"
    doc.add_paragraph("3. 阅读说明")
    doc.add_paragraph("如编号[76543210]。")
    doc.add_paragraph("5. 参考文献")
    doc.add_paragraph("PMID:0000001 stale")
    doc.add_paragraph("本次检测质控结果")
    path = tmp_path / "localized.docx"
    doc.save(path)
    ctx = {
        "reference_lookup": {"pmid": {"12345678": "PMID:12345678 Synthetic Study"}},
        "reference_section_display": {
            "include_trial_tables": True,
            "order": "appearance",
            "pmid_prefix": "PMID: ",
        },
    }
    TemplateRenderer(log_level="ERROR")._rebuild_reference_section(str(path), ctx)
    doc = Document(path)
    _feedback_layout(doc)
    assert str(doc.paragraphs[0].runs[0].font.color.rgb) == "0000FF"
    assert doc.paragraphs[0].runs[0].bold
    assert sum(p.text.startswith("*详细的化疗基因") for p in doc.paragraphs) == 2
    assert next(
        p for p in doc.paragraphs if p.text == "5. 检测结果说明"
    ).paragraph_format.page_break_before
    refs = doc.paragraphs[-4:-1]
    assert [p.text.split()[0] for p in refs] == ["PMID:", "NCT01234567", "CTR20234567"]
    assert len({p._p.pPr.numPr.numId.val for p in refs}) == 1
    assert not doc.paragraphs[-1]._p.xpath("./w:pPr/w:numPr")
    assert not any(p.text == "" for p in doc.paragraphs)


def test_feedback_immune_resets_inherited_red_and_keeps_hits(tmp_path):
    from docx.shared import RGBColor
    from reportgen.core.template_renderer import TemplateRenderer

    doc = Document()
    table = doc.add_table(rows=4, cols=3)
    for i, name in enumerate(["基因", "检测结果", "临床解读"]):
        table.cell(0, i).text = name
    for i, value in enumerate(["未检出有害变异", "CNV 未提供，待复核", "DEMO：c.1A>G，p.K1R"], 1):
        table.cell(i, 1).paragraphs[0].add_run(value).font.color.rgb = RGBColor(255, 0, 0)
    path = tmp_path / "immune.docx"
    doc.save(path)
    TemplateRenderer(log_level="ERROR")._restore_clinical_result_table_style(
        str(path), {"targeted_summary_rows": []}
    )
    rows = Document(path).tables[0].rows
    assert [str(row.cells[1].paragraphs[0].runs[-1].font.color.rgb) for row in rows[1:]] == [
        "000000",
        "000000",
        "FF0000",
    ]


def test_feedback_priority_is_by_site_not_by_gene(monkeypatch):
    from reportgen.core import template_bridge_358 as bridge
    from reportgen.models.report_data import ReportData
    from reportgen.rules.lung_final import _add_summary_rows

    monkeypatch.setattr(
        bridge, "_build_targeted_drug_brand_summary_result", lambda *a, **kw: ("", [])
    )
    data = ReportData()
    rows = [
        {"gene": "DEMO", "cHGVS": c, "pHGVS": p, "benefit_drugs": drug}
        for c, p, drug in [("c.1A>G", "p.K1R", "示例甲（C）"), ("c.2A>G", "p.K2R", "示例乙（A）")]
    ]
    for key in ("targeted_drug_tips", "all_variants", "gene_knowledge_sections", "variants_2_1"):
        data.set_table(key, rows)
    _add_summary_rows(data, base_path=".", brand_display={})
    for key in ("targeted_summary_rows", "gene_knowledge_sections", "variants_2_1"):
        assert [r["cHGVS"] for r in data.get_table(key)] == ["c.2A>G", "c.1A>G"]


def test_feedback_chemo_emphasis_and_reading_break_are_scoped():
    from reportgen.core.processors.lung_final import _feedback_layout

    doc = Document()
    summary = doc.add_table(rows=3, cols=1)
    summary.cell(0, 0).text = "化疗药物检测基因有效性预测"
    summary.cell(1, 0).paragraphs[0].add_run("示例甲").bold = True
    summary.cell(2, 0).text = "AB（示例甲+示例乙）"
    detail = doc.add_table(rows=2, cols=1)
    detail.cell(0, 0).text = "检测位点等级检测结果用药提示"
    body = detail.cell(1, 0).paragraphs[0]
    body.add_run("结果解析：简介。提示您")
    body.add_run("在接受示例甲治疗时，示例结论。")
    dosing = doc.add_table(rows=2, cols=1)
    dosing.cell(0, 0).text = "化疗方案用法用量"
    units = dosing.cell(1, 0).paragraphs[0]
    units.add_run("示例2 mg/(m")
    units.add_run("2.d) 和 mg/(m2.d)")
    doc.add_paragraph("第三部分：基因变异及相应靶向/免疫药物解析")
    doc.add_paragraph("药物疗效临床解析：")
    doc.add_paragraph("示例内容")
    doc.add_paragraph("潜在负相关靶向/免疫药物解析")
    doc.add_paragraph("无。")
    reading = doc.add_paragraph("3. 阅读说明")
    for _ in range(2):
        _feedback_layout(doc)
        assert not summary.cell(1, 0).paragraphs[0].runs[0].bold
        assert summary.cell(2, 0).paragraphs[0].runs[0].bold
        assert body.text == "结果解析：简介。提示您在接受示例甲治疗时，示例结论。"
        assert "".join(r.text for r in body.runs if str(r.font.color.rgb) == "0000FF") == (
            "提示您在接受示例甲治疗时，示例结论。"
        )
        assert units.text == "示例2 mg/(m2.d) 和 mg/(m2.d)"
        assert [r.text for r in units.runs if r.font.superscript] == ["2", "2"]
        assert reading.paragraph_format.page_break_before


def test_feedback_gene_list_keeps_reviewed_type_size_in_compact_rows(tmp_path):
    config = ROOT / "panels" / PANEL / "rules/style.yaml"
    style = yaml.safe_load(config.read_text())["style"]
    doc = Document()
    table = doc.add_table(rows=2, cols=1)
    table.cell(0, 0).text = "Gene List for MLseq (n=588)"
    table.cell(1, 0).text = "GENE"
    path = tmp_path / "gene-list.docx"
    doc.save(path)
    TemplateRenderer(log_level="ERROR")._compact_gene_list_tables(
        str(path), {"panel_style": style}
    )
    result = Document(path).tables[0]
    assert result.cell(0, 0).paragraphs[0].runs[0].font.size.pt == 14
    assert result.cell(1, 0).paragraphs[0].runs[0].font.size.pt == 10.5
    assert result.rows[1].height_rule == WD_ROW_HEIGHT_RULE.EXACTLY
    assert result.rows[1].height.cm <= 0.73


def test_feedback_immune_hit_and_unverified_cnv_have_independent_colors(tmp_path):
    doc = Document()
    table = doc.add_table(rows=2, cols=3)
    for column, heading in enumerate(("基因", "检测结果", "临床解读")):
        table.cell(0, column).text = heading
    para = table.cell(1, 1).paragraphs[0]
    para.add_run("DEMO：c.1")
    para.add_run("A>G，p.K1R\nCNV未提供，无法判定，待复核")
    from docx.shared import Twips

    table.rows[1].height = Twips(567)
    table.rows[1].height_rule = WD_ROW_HEIGHT_RULE.EXACTLY
    path = tmp_path / "mixed.docx"
    doc.save(path)
    TemplateRenderer(log_level="ERROR")._restore_clinical_result_table_style(
        str(path), {"targeted_summary_rows": []}
    )
    result = Document(path).tables[0]
    assert result.rows[1].height_rule == WD_ROW_HEIGHT_RULE.AT_LEAST
    assert result.rows[1].height.twips == 567
    actual = result.cell(1, 1).paragraphs[0]
    assert actual.text == para.text
    assert "".join(r.text for r in actual.runs if str(r.font.color.rgb) == "FF0000") == (
        "DEMO：c.1A>G，p.K1R"
    )
    assert str(actual.runs[-1].font.color.rgb) == "000000"


def test_feedback_conditions_are_linked_to_each_table_and_qa_detects_loss():
    from reportgen.core.processors.lung_final import (
        _place_drug_notes,
        check_drug_notes,
        drug_table_context,
    )

    notice = "【疾病范围/分期未提供；伴随诊断状态未明确】"
    raw = "示例甲（A）\n" + notice + "\n【待报告组审】"
    source = dict(gene="DEMO", variant_site="c.1A>G,\np.K1R", benefit_drugs=raw)
    second = dict(gene="DEMO", locus="c.2A>G", caution_drugs="示例乙（C）\n" + notice)
    context = {"targeted_summary_rows": [source], "variants_2_1": [source, second]}
    rendered = drug_table_context(context)
    assert rendered["targeted_drug_tips"][0]["benefit_drugs"] == "示例甲（A）\n【待报告组审】"
    assert rendered["variants_2_1"][1]["caution_drugs"] == "示例乙（C）"
    assert source["benefit_drugs"] == raw and notice in second["caution_drugs"]
    doc = Document()
    for heading in ("基因突变位点潜在获益靶向药物", "基因名称基因突变信息靶向药物信息"):
        doc.add_table(rows=2, cols=1).cell(0, 0).text = heading
    _place_drug_notes(doc, context)
    assert check_drug_notes(doc, context) == {"status": "PASS", "verified": 2, "expected": 2}
    assert all("DEMO c.1A>G,p.K1R" in p.text and notice in p.text for p in doc.paragraphs)
    assert "c.2A>G" not in doc.paragraphs[0].text and "c.2A>G" in doc.paragraphs[1].text
    doc.paragraphs[0].text = doc.paragraphs[1].text
    assert check_drug_notes(doc, context)["status"] == "FAIL"
    doc.paragraphs[1].clear()
    assert check_drug_notes(doc, context)["verified"] == 0


def test_feedback_gene_labels_match_reference_without_changing_canonical_list(tmp_path):
    from reportgen.core.processors.docx import _style_gene_list
    from reportgen.core.review_candidate_contract import _check_gene_list

    panel = ROOT / "panels" / PANEL
    cfg = yaml.safe_load((panel / "rules/style.yaml").read_text())["style"]
    baseline = panel / "review_baselines/lung588_final_review_candidate_v2.yaml"
    contract = yaml.safe_load(baseline.read_text())["gene_list"]
    original = Document(TEMPLATE)
    table = next(t for t in original.tables if contract["header"] in t.cell(0, 0).text)
    doc = Document()
    doc._element.body.insert(0, table._tbl)
    doc.add_paragraph("C8ORF34")
    path = tmp_path / "labels.docx"
    doc.save(path)
    ctx = SimpleNamespace(
        output_path=str(path), template_path=TEMPLATE,
        template_context={"panel_style": cfg}, renderer=TemplateRenderer(log_level="ERROR")
    )
    checks = {}

    def record(name, passed, **_):
        checks[name] = passed

    _check_gene_list(record, doc, contract, "TEMPLATE")
    assert all(checks.values())
    _style_gene_list(ctx)
    result = Document(path)
    _check_gene_list(record, result, contract, "OUTPUT")
    assert checks["OUTPUT_GENE_LIST_DISPLAY_SHA256"] and all(checks.values())
    assert result.paragraphs[0].text == "C8ORF34"
    assert result.tables[0].rows[1].height_rule == WD_ROW_HEIGHT_RULE.AT_LEAST
    assert result.tables[0].rows[73].height.twips == 474
    label = next(t for t in result.tables[0]._tbl.iter(qn("w:t")) if t.text == "C8orf34")
    label.text = "C8ORF34"
    _check_gene_list(record, result, contract, "OUTPUT")
    assert not checks["OUTPUT_GENE_LIST_DISPLAY_SHA256"] and checks["OUTPUT_GENE_LIST_SHA256"]
    label.text = "OTHER"
    _check_gene_list(record, result, contract, "OUTPUT")
    assert not checks["OUTPUT_GENE_LIST_SHA256"]
