"""Shared source scope, paragraph traceability and isolated draft controls."""

import json
from copy import deepcopy
from pathlib import Path

import pytest
from docx import Document
from reportgen.core.qa_report import _build_business_checks, _part3_locations, _part3_segments
from reportgen.knowledge.history import HistoryCatalog
from reportgen.models.report_data import ReportData
from reportgen.rules.part3 import apply_part3_cross_cancer_policy, resolve_part3_policy
from scripts.audit_historical_knowledge import inventory, new_pairs, panel_scopes, prioritize

ROOT = Path(__file__).resolve().parents[2]
POLICY = {
    "enabled": True,
    "cross_cancer_residual_scan": {
        "enabled": True,
        "scan_scope": "part3",
        "terms": ["结直肠癌", "colon cancer"],
        "runtime_action": "warn_only",
        "suppressed_text": "待专项复核。",
    },
}


def test_scoped_cell_without_disease_name_is_audited_and_never_materializes_in_isolation():
    data = ReportData()
    origin = HistoryCatalog({}).add(
        "SYN", "mutation_analysis", "旧知识", "kb.xlsx", "示例!G3", "colorectal"
    )
    data.set_table(
        "gene_knowledge_sections",
        [
            {
                "gene": "SYN",
                "_legacy_cancer_source": origin,
                "fixed_domain_text": "保留结构域",
                "mutation_narrative": "旧知识及随附结论",
                "mutation_analysis": "保留结构域\n旧知识及随附结论",
            }
        ],
    )
    isolated = deepcopy(data)
    review = apply_part3_cross_cancer_policy(data, POLICY)
    assert review["matched_field_count"] == 2
    assert review["issue_count"] == 1
    assert review["suppressed_field_count"] == 0
    assert "旧知识" in data.get_table("gene_knowledge_sections")[0]["mutation_analysis"]
    assert "_legacy_cancer_source" not in str(data.context)
    assert "旧知识" not in json.dumps(review, ensure_ascii=False)
    data.set_field("part3_cross_cancer_residual_scan", POLICY["cross_cancer_residual_scan"])
    checks = _build_business_checks("", data.context, "synthetic", part3_compact_text="旧知识")
    assert checks["part3_knowledge_review"]["status"] == "WARN"
    strict = resolve_part3_policy(POLICY, isolate=True)
    hidden = apply_part3_cross_cancer_policy(isolated, strict)
    assert hidden["issue_count"] == 1 and hidden["suppressed_field_count"] == 2
    assert "旧知识" not in str(isolated.context)
    assert "随附结论" not in str(isolated.context)
    assert "保留结构域" in isolated.get_table("gene_knowledge_sections")[0]["mutation_analysis"]
    assert POLICY["cross_cancer_residual_scan"]["runtime_action"] == "warn_only"


def test_real_word_run_table_leak_and_missing_heading_fail_in_isolated_review():
    doc = Document()
    doc.add_paragraph("第三部分：基因变异及相应靶向/免疫药物解析")
    para = doc.add_table(rows=1, cols=1).cell(0, 0).paragraphs[0]
    para.add_run("CoLoN ")
    para.add_run("CANCER")
    doc.add_paragraph("第四部分：附录")
    doc.add_paragraph("结直肠癌")
    policy = resolve_part3_policy(POLICY, isolate=True)
    scan = policy["cross_cancer_residual_scan"]
    section = _part3_segments(doc, scan)
    assert len(section) == 2 and section[-1][0].startswith("xml_paragraph")
    data = ReportData()
    data.set_field("part3_cross_cancer_residual_scan", scan)
    data.set_table("drug_benefit_sections", [{"gene": "SYN", "clinical": "COLON Cancer"}])
    result = apply_part3_cross_cancer_policy(data, policy)
    assert result["suppressed_field_count"] == 1
    assert data.get_table("drug_benefit_sections")[0]["clinical"] == "待专项复核。"
    for content in (None, section[-1][1]):
        checks = _build_business_checks("", data.context, "synthetic", part3_compact_text=content)
        assert checks["part3_cross_cancer_residuals"]["status"] == "FAIL"
    locations = _part3_locations(section, data.context, scan["terms"])
    assert len(locations) == 1 and locations[0]["candidates"][0]["match"] == "exact"


def test_same_prose_in_two_records_stays_distinct_and_contains_no_case_text():
    catalog = HistoryCatalog({})
    rows = []
    for number in (15, 18):
        meta = catalog.add("SYN", "clinical", "结直肠癌历史段落", "kb.xlsx", f"用药!I{number}")
        meta["row"] = number
        rows.append(
            {
                "gene": "SYN",
                "clinical": "结直肠癌历史段落",
                "drug_type": "benefit",
                "_kb_rows": [number],
                "variant_site": "SYNTHETIC_PRIVATE_ID",
            }
        )
    data = ReportData()
    data.set_table("drug_analysis_sections", rows)
    result = apply_part3_cross_cancer_policy(data, POLICY, history=catalog)
    assert result["issue_count"] == 2
    assert [item["sources"][0]["row"] for item in result["rows"]] == [15, 18]
    assert "SYNTHETIC_PRIVATE_ID" not in str(result)
    assert "历史段落" not in str(result)
    assert "_kb_rows" not in str(data.context)


def test_no_policy_downgrade_or_isolation_without_valid_scope():
    strict = resolve_part3_policy(POLICY, isolate=True)
    assert resolve_part3_policy(strict, isolate=False) == strict
    with pytest.raises(ValueError):
        resolve_part3_policy({}, isolate=True)
    for change in (
        {"terms": []},
        {"runtime_action": "ignore"},
        {"suppressed_text": "COLON CANCER"},
    ):
        bad = deepcopy(POLICY)
        bad["cross_cancer_residual_scan"].update(change)
        with pytest.raises(ValueError):
            resolve_part3_policy(bad, isolate=True)


def test_all_shared_packages_declare_scope_and_inventory_has_no_raw_workbook_text(tmp_path):
    data = inventory()
    assert data["panels"]["crc_358_msi"] == "colorectal"
    assert data["panels"]["lung_588_pdl1"] == "suppress_unsafe_fields"
    assert data["panels"]["solid_6"] == "suppress_unsafe_fields"
    baseline = ROOT / "backend/tests/baselines/historical_workbook_20261217.json"
    previous = json.loads(baseline.read_text(encoding="utf-8"))
    original = json.loads(baseline.with_name("historical_workbook_20261212.json").read_text())
    assert original["workbook_sha256"] == previous["workbook_sha256"] == data["workbook_sha256"]
    assert not new_pairs(original, previous), "原有知识风险不得从基线移除"
    added = new_pairs(previous, original)
    assert added and all(previous["candidates"][key]["restricted_citations"] for key, _ in added)
    assert not new_pairs(data, previous), "请核对新增的历史知识候选"
    items = list(data["candidates"].values())
    assert items and all(len(it["source_id"]) == 64 and "text" not in it for it in items)
    assert any(
        it["scope"] == "colorectal" and it["location"].startswith("基因变异解析!G") for it in items
    )
    assert not any("crc_358_msi" in item["candidate_panels"] for item in items)
    folder = tmp_path / "panels/new_panel"
    folder.mkdir(parents=True)
    (folder / "panel.yaml").write_text("panel_id: new_panel\nenhancer: x:CRC358Enhancer\n")
    with pytest.raises(ValueError, match="缺少"):
        panel_scopes(tmp_path, set())
    (tmp_path / "stale.qa.json").write_text(
        json.dumps(
            {
                "case_result": {"project_type": "lung_588_pdl1", "id": "stale"},
            }
        )
    )
    with pytest.raises(ValueError, match="已变化"):
        prioritize(data, [tmp_path])


def test_lung_default_and_explicit_isolation_resolve_to_same_preview(tmp_path):
    from reportgen.core.golden_case import build_lung_588_pdl1_golden_input

    from app.services.reportgen_bridge import ReportGenBridge

    bridge = ReportGenBridge(str(ROOT / "config"), str(ROOT / "templates"))
    fixture = build_lung_588_pdl1_golden_input(tmp_path / "SYN-L588-GOLDEN.xlsx")
    excel = bridge.read_excel(str(fixture.excel_file))
    options = {"excel_data": excel, "project_type": "lung_588_pdl1"}
    plain = bridge.build_preview_summary(**options)
    isolated = bridge.build_preview_summary(
        **options, clinical_info={"_isolate_historical_knowledge": True}
    )
    assert isolated["case_result"]["id"] == plain["case_result"]["id"]
    assert isolated["knowledge_review"]["action"] == "suppress_unsafe_fields"
    assert plain["knowledge_review"]["action"] == "suppress_unsafe_fields"
    assert isolated["cnv_sources"]["state"] == "neutral"
    for key in ("variants", "drugs", "biomarkers"):
        assert isolated[key] == plain[key]
    result = bridge.generate_report(
        excel_path=str(fixture.excel_file),
        project_type="lung_588_pdl1",
        output_dir=str(tmp_path / "stale"),
        clinical_info={
            "_expected_case_id": "stale-pre-isolation-preview",
            "_isolate_historical_knowledge": True,
        },
    )
    assert not result["success"] and "重新预览" in str(result["errors"])


def test_short_template_keeps_guide_table_out_of_patient_findings():
    doc = Document()
    doc.add_paragraph("靶向用药提示解析")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "病例解析包含结直肠癌"
    doc.add_paragraph("3. 阅读说明")
    doc.add_table(rows=1, cols=1).cell(0, 0).text = "药物介绍包含结直肠癌"
    doc.add_paragraph("4. 参考文献")
    guide = []
    section = _part3_segments(
        doc, {"start_heading": "靶向用药提示解析", "end_heading": "4. 参考文献"}, explanatory=guide
    )
    assert [value for _, value in section] == ["靶向用药提示解析", "病例解析包含结直肠癌"]
    assert [value for _, value in guide] == ["3. 阅读说明", "药物介绍包含结直肠癌"]


def test_restricted_reference_title_links_back_to_exact_workbook_cell():
    catalog = HistoryCatalog({"path": "synthetic.xlsx"})
    source = catalog.add("TEST", "intro", "背景[1234567]", "synthetic.xlsx", "gene!B2")
    catalog.add("TEST", "intro", "其他文字[1234567]", "synthetic.xlsx", "gene!B3")
    report = ReportData()
    report.set_field("reference_lookup", {"pmid": {"1234567": "Colon cancer evidence"}})
    report.set_table("gene_knowledge_sections", [{"gene": "TEST", "intro": "背景[1234567]"}])
    review = apply_part3_cross_cancer_policy(
        report, resolve_part3_policy(POLICY, isolate=True), history=catalog
    )
    hit, = review["rows"]
    assert hit["issue_id"] == source["source_id"]
    assert hit["restricted_citations"] == ["1234567"]
    assert hit["sources"][0]["location"] == "gene!B2"
    assert "背景" not in str(review)
    assert "1234567" not in str(report.get_table("gene_knowledge_sections"))
