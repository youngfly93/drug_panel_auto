"""Delivery decisions over synthetic files. No live storage or reviewer accounts."""

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from reportgen.core.qa_report import _build_business_checks
from starlette.requests import Request

from app.api import report
from app.models.task import Task, TaskResult
from app.schemas.report import ReviewStateUpdate

from .synthetic_receipt import synthetic_case


def write_qa(path, code=None, status="PASS", **extra):
    payload = {
        "status": status,
        "case_result": synthetic_case(),
        "metrics": {"output_sha256": hashlib.sha256(path.read_bytes()).hexdigest()},
        "issues": [{"level": "warning", "code": code, "message": "synthetic"}] if code else [],
        **extra,
    }
    path.with_suffix(".qa.json").write_text(json.dumps(payload))


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.setattr(report, "record_audit_event", Mock())
    path = tmp_path / "test.docx"
    path.write_bytes(b"SYNTHETIC")
    write_qa(path)
    task = Task(
        id="synthetic",
        task_type="single",
        project_type="crc_358_msi",
        status="completed",
        output_path=str(path),
        errors="[]",
        warnings="[]",
    )
    db = Mock()
    db.query.return_value.filter.return_value.first.return_value = task

    def decide(status="delivered", **options):
        return report.update_review_state(
            task.id,
            ReviewStateUpdate(status=status, **options),
            Request({"type": "http", "headers": []}),
            db=db,
            reviewer=Mock(),
        ).data

    return task, db, path, decide


def blocked(review, code):
    task, db, _, decide = review
    gate = report._quality_gate_payload(task, db)
    assert code in {i["code"] for i in gate["issues"] if i["level"] == "blocker"}
    for override in (False, True):
        with pytest.raises(HTTPException) as exc:
            decide(override_gate=override)
        assert exc.value.status_code == 409


def test_d01_d05_missing_invalid_or_failed_qa(review):
    _, _, path, decide = review
    qa = path.with_suffix(".qa.json")
    qa.unlink()
    decide("reviewed")
    blocked(review, "QA_MISSING")
    for text in ("[1]", "bad", '{"status":"PASS"}', '{"issues":123}'):
        qa.write_text(text)
        blocked(review, "QA_INVALID")
    write_qa(path, status="FAIL")
    blocked(review, "QA_FAIL")


def test_d02_d03_approval_is_for_one_version(review):
    _, _, path, decide = review
    blocked(review, "REVIEW_REQUIRED")
    decide("reviewed")
    path.write_bytes(b"changed")
    blocked(review, "OUTPUT_HASH_MISMATCH")
    write_qa(path)
    blocked(review, "REVIEW_STALE")
    decide("reviewed")
    write_qa(path, generation_id="regenerated")
    blocked(review, "REVIEW_STALE")
    decide("reviewed")
    decide("rejected")
    blocked(review, "REVIEW_REQUIRED")
    approved = decide("reviewed")
    assert decide()["evidence_sha256"] == approved["evidence_sha256"]


@pytest.mark.parametrize("project", ["lung_588_pdl1", "solid_150", "lung_13", "unknown_product"])
def test_d07_review_only_even_after_review(review, project):
    task, _, _, decide = review
    task.project_type = project
    decide("reviewed")
    blocked(review, "DRAFT_REVIEW_ONLY")


@pytest.mark.parametrize("code", ["PART3_CROSS_CANCER_RESIDUALS", "CNV_SOURCE_REVIEW", "UNKNOWN"])
def test_d02_critical_or_unclassified_warning(review, code):
    _, _, path, decide = review
    write_qa(path, code, status="WARN")
    decide("reviewed", note="review comment")
    blocked(review, code)


def test_d06_batch_reads_each_file(review):
    task, db, path, decide = review
    task.task_type, task.output_path, task.total_files = "batch", str(path.parent), 2
    task.completed_files, task.failed_files = 2, 0
    rows = []
    for index in range(2):
        p = path.with_name(f"{index}.docx")
        p.write_bytes(str(index).encode())
        write_qa(p)
        rows.append(
            TaskResult(
                task_id=task.id,
                file_index=index,
                output_path=str(p),
                warnings="[]",
                errors="[]",
                status="completed",
                validation_summary='{"qa_status":"PASS"}',
            )
        )
    db.query.return_value.filter.return_value.order_by.return_value.all.return_value = rows
    assert len(decide("reviewed")["evidence"]) == 2
    assert decide()["status"] == "delivered"
    p = Path(rows[1].output_path)
    p.with_suffix(".qa.json").unlink()
    blocked(review, "QA_MISSING")
    write_qa(p, "CNV_SOURCE_REVIEW", status="WARN")
    blocked(review, "CNV_SOURCE_REVIEW")
    write_qa(p, status="FAIL")
    blocked(review, "QA_FAIL")
    rows.pop()
    blocked(review, "BATCH_INCOMPLETE")


@pytest.mark.parametrize(
    ("text", "status"),
    [
        ("本次共检出体细胞变异：9个", "PASS"),
        ("本次检测到4个体细胞变异", "FAIL"),
        ("本次共检出体细胞变异：9个，本次检测到4个体细胞变异", "FAIL"),
        ("", "FAIL"),
    ],
)
def test_r02_required_summary_counts(text, status):
    checks = _build_business_checks(
        text,
        {"total_variants_count": 9, "required_summary_counts": ["total_variants_count"]},
        "lung_588_pdl1",
    )
    assert checks["case_total_count_consistency"]["status"] == status


def test_d04_r01_preview_final_word_and_qa_share_one_case(tmp_path):
    from reportgen.core.golden_case import build_lung_588_pdl1_golden_input

    from app.services.reportgen_bridge import ReportGenBridge

    root = Path(__file__).resolve().parents[2]
    bridge = ReportGenBridge(str(root / "config"), str(root / "templates"))
    fixture = build_lung_588_pdl1_golden_input(tmp_path / "SYN-L588-GOLDEN.xlsx")
    excel = bridge.read_excel(str(fixture.excel_file))
    form = {"signature_image_path": str(fixture.excel_file.with_suffix(".pdl1.png"))}
    project = "lung_588_pdl1"
    preview = bridge.build_preview_summary(
        excel_data=excel, clinical_info=form, project_type=project
    )
    identity = preview["case_result"]
    historical = "lung_588_pdl1_historical_golden_v1"
    alternate = bridge.build_preview_summary(
        excel_data=excel, clinical_info=form, project_type=project, template_name=historical
    )
    assert alternate["template"]["id"] == historical
    assert alternate["case_result"]["id"] != identity["id"]
    stale = bridge.generate_report(
        excel_path=str(fixture.excel_file),
        project_type=project,
        output_dir=str(tmp_path / "stale"),
        clinical_info={**form, "patient_name": "OTHER", "_expected_case_id": identity["id"]},
    )
    assert not stale["success"] and "重新预览" in str(stale["errors"])
    result = bridge.generate_report(
        excel_path=str(fixture.excel_file),
        project_type=project,
        output_dir=str(tmp_path / "final"),
        clinical_info={**form, "_expected_case_id": identity["id"]},
    )
    assert result["success"], result["errors"]
    path = Path(result["output_file"])
    qa = json.loads(path.with_suffix(".qa.json").read_text())
    summary = json.loads(path.with_suffix(".summary.json").read_text())
    provenance = json.loads(path.with_suffix(".field_provenance.json").read_text())
    assert qa["metrics"]["output_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert qa["case_result"] == summary["case_result"] == provenance["case_result"] == identity
    for key in ("variants", "biomarkers", "drugs", "template"):
        assert preview[key] == summary[key]
    for name in ("case_total_count_consistency", "case_drug_count_consistency"):
        assert qa["checks"][name]["status"] == "PASS"


def test_r03_zero_is_neither_missing_nor_negative():
    from reportgen.core.case_result import field_state

    assert field_state(0, numeric=True) == "zero"
    assert field_state(None, numeric=True) == "missing"
    assert field_state("?", numeric=True) == "parse_error"
    assert field_state(None, enabled=False) == "disabled"
    assert field_state(None, matched=False) == "no_match"
    assert field_state("阴性") == "negative"


def test_r05_non_crc_package_cannot_inherit_crc(tmp_path):
    from reportgen.core.enhancer_registry import CRC358Enhancer, PackageEnhancer, get_enhancer
    from reportgen.core.template_bridge_358 import load_panel_config

    assert isinstance(get_enhancer("crc_358"), CRC358Enhancer)
    assert type(get_enhancer("lung_588_pdl1")) is PackageEnhancer
    with pytest.raises(ValueError):
        load_panel_config(base_path=str(tmp_path), panel_id="synthetic_missing_panel")
    config = tmp_path / "own.yaml"
    config.write_text("panel_id: synthetic\n")
    local = load_panel_config(config_path=str(config), panel_id="synthetic")
    assert not local.crc_important_genes
    assert not local.immune_positive_rows
    assert not local.variant_filter_columns


def test_approval_rejects_obsolete_version_even_with_fresh_qa(review, monkeypatch):
    from app.services import delivery_integrity

    task, db, path, decide = review
    original = report._quality_gate_payload(task, db)["metrics"]["evidence_sha256"]
    write_qa(path, generation_id="regeneration")
    with pytest.raises(HTTPException) as exc:
        decide("reviewed", evidence_sha256=original)
    assert exc.value.status_code == 409
    decide("reviewed")
    monkeypatch.setattr(delivery_integrity, "version_hashes", lambda *_: {"rules_sha256": "a" * 64})
    blocked(review, "CASE_VERSION_STALE")
    write_qa(path, case_result=None)
    blocked(review, "CASE_RECEIPT_REQUIRED")


def test_only_layout_warnings_can_be_acknowledged(review):
    _, _, path, decide = review
    write_qa(path, "TOC_PAGE_NUMBERS_MISSING", "WARN")
    decide("reviewed")
    blocked(review, "REVIEW_NOTE_REQUIRED")
    decide("reviewed", note="目录与实际页码已核对")
    assert decide()["status"] == "delivered"


def test_r04_scope_and_variant_identity_for_multi_drug_rows(tmp_path):
    from reportgen.core.enhancer_registry import get_panel_registry
    from reportgen.core.golden_case import build_lung_588_pdl1_golden_input
    from reportgen.core.template_bridge_358 import enhance_report_data
    from reportgen.models.report_data import ReportData

    source = build_lung_588_pdl1_golden_input(tmp_path / "synthetic.xlsx").excel_data
    rows = source.table_data["Variations"]
    included = rows[0]
    rows.append(
        {**included, "Gene_Symbol": "OUT_OF_SCOPE", "ExistInsmall588": "0", "ExistIn552": "0"}
    )
    member = {
        "gene": included["Gene_Symbol"],
        "cHGVS": included["cHGVS"],
        "pHGVS": included.get("pHGVS_S"),
        "benefit_drugs": "synthetic A",
    }
    data = ReportData()
    data.set_table("variants_2_1", [member, {**member, "benefit_drugs": "synthetic B"}])
    package = get_panel_registry().get("lung_588_pdl1").package
    enhance_report_data(data, source, panel_package=package)
    sets = data.metadata["variant_sets"]
    assert len(sets["targeted"]) == data.get_field("drug_related_count") == 1
    assert set(sets["targeted"]) <= set(sets["detected"])
    assert all(row["gene"] != "OUT_OF_SCOPE" for row in data.get_table("summary_variants"))


@pytest.mark.parametrize("project", ["lung_329_pdl1", "lung_588_pdl1"])
def test_lung_section_23_has_own_rows_and_no_out_of_scope_genes(project):
    import yaml
    from reportgen.core.enhancer_registry import get_panel_registry
    from reportgen.core.template_bridge_358 import load_panel_config

    package = get_panel_registry().get(project).package
    config = load_panel_config(panel_package=package)
    genes = set(
        yaml.safe_load(package.resolve_rule_file("knowledge_coverage").read_text())[
            "reportable_genes"
        ]
    )
    assert not config.use_crc_defaults
    assert len({row["key"] for row in config.nccn_result_rows}) == 32
    assert {g for row in config.nccn_result_rows for g in row["genes"]} <= genes


@pytest.mark.parametrize("actual", [0, 4, None])
def test_drug_count_in_short_family_templates(actual):
    text = "" if actual is None else f"检出与靶向药物相关的临床变异共{actual}个"
    checks = _build_business_checks(
        text,
        {"drug_related_count": 0, "required_summary_counts": ["drug_related_count"]},
        "solid_66",
    )
    check = checks["case_drug_count_consistency"]
    assert check["status"] == ("PASS" if actual == 0 else "FAIL")


def test_failed_assay_read_is_not_silently_replaced_by_a_form_value(tmp_path):
    from openpyxl import load_workbook
    from reportgen.core.golden_case import build_lung_588_pdl1_golden_input

    from app.services.reportgen_bridge import ReportGenBridge

    root = Path(__file__).resolve().parents[2]
    path = tmp_path / "SYN-L588-GOLDEN.xlsx"
    build_lung_588_pdl1_golden_input(path)
    workbook = load_workbook(path)
    del workbook["TMB"]
    workbook.create_sheet("TMB").append(["unparseable"])
    workbook.save(path)
    bridge = ReportGenBridge(str(root / "config"), str(root / "templates"))
    excel = bridge.read_excel(str(path))
    assert excel.metadata["parse_failures"]["tmb_value"] == "TMB"
    with pytest.raises(ValueError, match="必检生物标志物"):
        bridge.build_preview_summary(
            excel_data=excel, clinical_info={"tmb_value": 0}, project_type="lung_588_pdl1"
        )
