"""Validation must use the panel's actual input contract and match coding events."""
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from scripts.validate_lung_small_panel_drafts import expected_variants, variant_matches


@pytest.mark.parametrize("panel,flag,expected", [
    ("lung_588", None, ["TEST", "OTHER"]),
    ("lung_13", "member", ["TEST"]),
])
def test_variant_oracle_uses_only_declared_membership(tmp_path, panel, flag, expected):
    package = SimpleNamespace(panel_id=panel, raw={"derived_input": {"membership_column": flag}})
    book = Workbook()
    sheet = book.active
    sheet.title = "Variations"
    sheet.append(["ExistIn552", "Gene_Symbol", "cHGVS", "pHGVS_S", "member", "ExistInsmall588"])
    sheet.append(["Ⅱ类", "TEST", "c.1A>C", "*", 1, "annotation"])
    sheet.append(["Ⅰ类", "OTHER", "c.2G>T", "p.G1V", 0, 1])
    sheet.append([1, "OTHER", "c.3C>A", "p.G1V", 1, 1])
    book.save(tmp_path / "input.xlsx")
    assert [x["gene"] for x in expected_variants(tmp_path / "input.xlsx", package)] == expected


@pytest.mark.parametrize("coding,protein,display,ok", [
    ("c.10delT", "p.F4Lfs*3", "c.10del,\np.F4Lfs*3", True),
    ("c.10delT", "p.F4Lfs*3", "c.10delA,\np.F4Lfs*3", False),
    ("c.10delT", "p.F4Lfs*3", "c.10del,\np.F4Lfs*31", False),
    ("c.21+1G>T", "*", "c.21+1G>T", True),
    ("c.21+1G>T", "*", "c.21+2G>T", False),
])
def test_draft_preserves_coding_identity(coding, protein, display, ok):
    expected = {"gene": "TEST", "c_hgvs": coding, "p_hgvs": protein}
    assert variant_matches(expected, [SimpleNamespace(text=x) for x in ["TEST", display]]) is ok


def test_draft_review_requires_scoped_warnings_and_real_render():
    from copy import deepcopy
    from scripts.validate_lung_small_panel_drafts import review_warnings_only

    data = {
        "qa_report": {
            "status": "WARN",
            "issues": [{"code": c, "level": "warning"} for c in (
                "CNV_SOURCE_REVIEW", "PART3_CROSS_CANCER_SUPPRESSION", "PIPELINE_WARN"
            )],
            "checks": {
                "part3_cross_cancer_suppression": {"status": "WARN"},
                "cnv_source_review": {"status": "WARN"},
                "pipeline": {"status": "WARN"},
                "part3_cross_cancer_residuals": {"status": "PASS", "scope_found": True},
                "visual_render": {"status": "PASS", "requested": "all", "required": True,
                                  "pixel_check": {"status": "PASS"}},
            },
        },
        "stage_results": [
            {"name": "PanelRuleExecutionStage", "status": "WARN",
             "issues": [{"level": "WARNING", "code": "PART3_CROSS_CANCER_FIELDS_SUPPRESSED"}]},
            {"name": "QAStage", "status": "WARN",
             "issues": [{"level": "WARNING", "code": "QA_REPORT_WARN"}]},
        ],
    }
    assert review_warnings_only(data, "lung_62")
    assert not review_warnings_only(data, "lung_588_pdl1")
    for key in ("visual_render", "part3_cross_cancer_residuals", "unknown_check"):
        unsafe = deepcopy(data)
        unsafe["qa_report"]["checks"][key] = {"status": "FAIL"}
        assert not review_warnings_only(unsafe, "lung_62")
    unsafe = deepcopy(data)
    unsafe["stage_results"][0]["issues"][0]["code"] = "UNRELATED_WARNING"
    assert not review_warnings_only(unsafe, "lung_62")
    unsafe = deepcopy(data)
    unsafe["qa_report"]["issues"].append({"level": "warning", "code": "UNKNOWN"})
    assert not review_warnings_only(unsafe, "lung_62")
    assert data["qa_report"]["status"] == "WARN"


def test_marker_uses_single_unnumbered_reference_section(tmp_path):
    from docx import Document
    from reportgen.core.template_renderer import TemplateRenderer

    path = tmp_path / "test.docx"
    doc = Document()
    for line in ("__PART3_MARKER__", "第四部分：附录", "参考文献", "PMID:5555555 stale"):
        doc.add_paragraph(line)
    doc.save(path)
    renderer = TemplateRenderer(log_level="ERROR")
    ctx = {
        "gene_knowledge_sections": [{"gene": "TEST", "header": "TEST", "intro": "Evidence [1234567]"}],
        "gene_references": ["PMID:5555555 uncited"],
        "reference_lookup": {"pmid": {"1234567": "PMID:1234567 cited"}},
    }
    renderer._render_part3_formatted(str(path), ctx)
    renderer._rebuild_reference_section(str(path), ctx)
    text = [p.text.strip() for p in Document(path).paragraphs]
    assert text.count("参考文献") == 1
    assert "PMID:1234567 cited" in text
    assert "5555555" not in "".join(text)


def test_previous_reference_contract_preserves_legacy_registry_format(tmp_path):
    from docx import Document
    from reportgen.core.template_renderer import TemplateRenderer

    path = tmp_path / "legacy.docx"
    doc = Document()
    for line in ("[CTR20201234]", "5. 参考文献", "PMID:5555555 stale"):
        doc.add_paragraph(line)
    doc.save(path)
    TemplateRenderer(log_level="ERROR")._rebuild_reference_section(str(path), {})
    assert Document(path).paragraphs[-1].text == "CTR20201234 https://clinicaltrials.gov."


def test_no_ihc_control_rejects_partial_or_invented_result():
    from scripts.validate_lung_small_panel_drafts import _missing_ihc_only

    missing = ["pdl1_assay_profile_id", "pdl1_source_record_id", "pdl1_source_record_date",
               "pdl1_specimen_id", "pdl1_image_disposition", "pdl1_image_path"]
    failures = [{"field": field, "reason": "per_case_provenance_missing"} for field in missing]
    stage = {"issues": [{"level": "WARNING", "code": "PANEL_PDL1_PRODUCT_CONTRACT_WARNING",
                         "details": {"failures": failures}}]}
    context = {"pdl1_tps_display": "未提供", "pdl1_cps_display": "未提供",
               "pdl1_result_display": "未提供", "pdl1_image_missing_notice": "未提供"}
    assert _missing_ihc_only(stage, context)
    assert not _missing_ihc_only(stage, dict(context, pdl1_result_display="阳性"))
    assert not _missing_ihc_only(stage, dict(context, pdl1_tps="0"))
    assert not _missing_ihc_only(stage, dict(context, pdl1_cps=0))
    failures.pop()
    assert not _missing_ihc_only(stage, context)
