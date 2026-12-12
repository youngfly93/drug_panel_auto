"""Exercise the four expansion layouts with synthetic empty and long workbooks."""
import os
from pathlib import Path
from zipfile import ZipFile

import pytest
from docx import Document
from docx.oxml import parse_xml
from docx.oxml.ns import qn
from openpyxl import load_workbook
from reportgen.core.enhancer_registry import get_panel_registry
from reportgen.core.qa_report import _build_business_checks, _read_part3_text
from reportgen.core.report_generator import ReportGenerator
from reportgen.docx_sections import find_reference_section_bounds

from .test_expansion_panels import _write_synthetic_workbook

ROOT = Path(__file__).resolve().parents[2]
FAMILIES = {
    "A": "solid_733_pdl1_msi",
    "B": "crc_35_msi",
    "C": "ovarian_hrd",
    "D": "solid_66_pdl1",
}


@pytest.mark.parametrize("panel", ("solid_733_pdl1_msi", "solid_1350", "solid_1350_pdl1_msi"))
def test_short_guideline_notice_shares_the_previous_page(panel):
    package = get_panel_registry().get(panel).package
    with ZipFile(package.resolve_template_file()) as doc:
        body = parse_xml(doc.read("word/document.xml")).find(qn("w:body"))
    notices = [
        p for p in body.findall(qn("w:p"))
        if "癌种专属指南及推荐方案未核对" in "".join(t.text or "" for t in p.iter(qn("w:t")))
    ]
    assert len(notices) == 1
    page_break = notices[0].find(f"{qn('w:pPr')}/{qn('w:pageBreakBefore')}")
    assert page_break is None or page_break.get(qn("w:val")) in {"false", "0", "off"}


@pytest.mark.parametrize(
    "heading,following",
    [("3. 参考文献", "高通量测序检测方法说明"), ("4. 参考文献", "5. 附录")],
)
def test_references_exclude_inline_citations_and_following_material(heading, following):
    sections = ["参考文献：", "诊疗知识参考文献", heading, "PMID:111111", following, "参考文献："]
    assert find_reference_section_bounds(sections) == (2, 4)


@pytest.mark.parametrize("panel", ("solid_6", "solid_66", "solid_66_pdl1", "lung_20"))
def test_short_template_scans_only_case_interpretations(panel):
    from copy import deepcopy

    from scripts.build_expansion_draft_packages import bind_review_contract

    package = get_panel_registry().get(panel).package
    policy = package.raw["part3_knowledge"]["cross_cancer_residual_scan"]
    rebuilt = deepcopy(package.raw)
    scan = rebuilt["part3_knowledge"]["cross_cancer_residual_scan"]
    scan.pop("start_heading")
    scan.pop("end_heading")
    bind_review_contract(rebuilt, package.resolve_template_file())
    assert scan == policy
    term = scan["terms"][0]
    doc = Document()
    doc.add_paragraph(term)
    doc.add_paragraph(scan["start_heading"])
    body = doc.add_paragraph("合成病例")
    doc.add_paragraph(scan["end_heading"])
    doc.add_paragraph(term)
    for text, expected in (("合成病例", "PASS"), (term, "WARN")):
        body.text = text
        extracted = _read_part3_text(doc, scan)
        assert extracted and text in extracted
        checks = _build_business_checks(
            term, {"part3_cross_cancer_residual_scan": scan}, panel, part3_compact_text=extracted,
        )
        assert checks["part3_cross_cancer_residuals"]["status"] == expected


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("size", (0, 36))
def test_real_pages_keep_the_selected_case_and_counts(tmp_path, family, size):
    panel = FAMILIES[family]
    package = get_panel_registry().get(panel).package
    book = tmp_path / "SYNTHETIC.xlsx"
    _write_synthetic_workbook(
        book, name="合成联调", sid="SYNTHETIC", diag="合成文字" * (48 if size else 1),
        proj=panel, membership_col=package.raw.get("derived_input", {}).get("membership_column"),
    )
    workbook = load_workbook(book)
    table = workbook["Variations"]
    columns, row = list(table.values)[:2]
    table.delete_rows(2, table.max_row)
    for number in range(size):
        values = list(row)
        values[columns.index("cHGVS")] = f"c.{100 + number}G>A"
        values[columns.index("pHGVS_S")] = f"p.A{100 + number}B"
        table.append(values)
    if not size:
        for sheet in ("HRD", "PD-L1"):
            if sheet in workbook.sheetnames:
                del workbook[sheet]
    workbook.save(book)
    generator = ReportGenerator(config_dir=str(ROOT / "config"), log_level="ERROR")
    opts = {
        "project_type": panel, "project_name": package.display_name,
        "template_file": str(package.resolve_template_file()),
    }
    preview = generator.preview(excel_data=generator.excel_reader.read(str(book)), **opts)
    visual = os.getenv("REPORTGEN_FAMILY_RENDER") == "all"
    result = generator.generate(
        excel_file=str(book), output_dir=str(tmp_path / "out"), **opts,
        expected_case_id=preview["case_result"]["id"], template_contract_mode="fail",
        qa_visual_render="all" if visual else "none", qa_visual_render_required=visual,
        qa_visual_render_dpi=84, qa_visual_render_timeout_seconds=180,
    )
    assert result["success"], result.get("errors")
    qa = result["qa_report"]
    assert qa["case_result"] == preview["case_result"]
    assert preview["variants"]["total"] == size
    assert qa["checks"]["template_contract"]["status"] == "PASS"
    assert qa["checks"]["toc_page_numbers"]["status"] == "PASS"
    if family == "D":
        assert qa["checks"]["part3_cross_cancer_residuals"]["status"] == "PASS"
    if visual:
        pages = qa["checks"]["visual_render"]
        assert pages["status"] == "PASS", pages["message"]
        assert pages["rendered_pages"]
    assert not [item["code"] for item in qa["issues"] if item["level"] == "error"]
    with ZipFile(result["output_file"]) as doc:
        body = parse_xml(doc.read("word/document.xml"))
    text = "".join(t.text or "" for t in body.iter(qn("w:t")))
    assert "合成联调" in text and "非临床交付" in text
    assert "c.524G>A" not in text
    assert ("c.135G>A" in text) == bool(size)
    if family in {"C", "D"}:
        paragraphs = [
            "".join(t.text or "" for t in p.iter(qn("w:t"))).strip()
            for p in body.find(qn("w:body")).findall(qn("w:p"))
        ]
        start, end = find_reference_section_bounds(paragraphs)
        assert start is not None and end < len(paragraphs)
        assert paragraphs[start] == ("3. 参考文献" if family == "C" else "4. 参考文献")
        assert paragraphs[end] == ("高通量测序检测方法说明" if family == "C" else "5. 附录")
        assert any(paragraphs[start + 1:end])
        if not size:
            assert "本报告未生成患者级动态参考文献" in paragraphs[start + 1]
