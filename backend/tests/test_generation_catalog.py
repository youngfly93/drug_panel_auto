# ruff: noqa: E402, I001
"""Check that the web catalog, resolver, source contracts and delivery gate agree."""
import json
import sys
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft7Validator

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT, ROOT / "backend"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from app.config import settings
from app.services.clinical_info_service import get_clinical_form_schema
from app.services.generation_catalog import generation_catalog, resolve_generation_template
from app.services.reportgen_bridge import ReportGenBridge
from reportgen.core.enhancer_registry import get_panel_registry
from reportgen.core.review_toc import _pages
from reportgen.models.excel_data import ExcelDataSource
from reportgen.models.report_data import ReportData
from reportgen.panels.input_contract import map_optional_panel_fields
from reportgen.panels.input_scope import scope_panel_excel
from reportgen.panels.release_scope import PanelReleaseDisabledError


def _package(pid):
    return get_panel_registry().get(pid).package


def _resolve(pid, template=None):
    return resolve_generation_template(pid, template, str(ROOT / "templates"))


def test_schema_and_registry_match_all_generation_choices(monkeypatch):
    monkeypatch.delenv("REPORTGEN_DISABLED_PROJECT_TYPES", raising=False)
    monkeypatch.setattr(settings, "disabled_project_types", "")
    catalog = {panel.id: panel for panel in generation_catalog()}
    bridge = ReportGenBridge(str(ROOT / "config"), str(ROOT / "templates"))
    schema = Draft7Validator(json.loads((ROOT / "docs/schemas/panel.schema.json").read_text()))
    for manifest in (ROOT / "panels").glob("*/panel.yaml"):
        data = yaml.safe_load(manifest.read_text())
        schema.validate(data)
        pid = data["panel_id"]
        panel = catalog[pid]
        assert str(ROOT) not in panel.model_dump_json()
        governance = data.get("release_governance", {})
        assert panel.available == (governance.get("web_enabled") is not False)
        if not panel.available:
            assert not panel.templates
            continue
        assert panel.templates[0].id == data["default_template"]
        assert {t.id for t in panel.templates} == {
            t["id"] for t in data["templates"] if t["status"] != "deprecated"
        }
        assert _resolve(pid) == _resolve(pid, panel.default_template)
        for option in panel.templates:
            path = _resolve(pid, option.id)
            assert path.is_file()
            assert _resolve(pid, path.name) == path
        if panel.review_only:
            assert panel.status == "draft"
            assert "评审草稿" in data["naming"]["output_pattern"]
            assert bridge.infer_project_type_from_text(panel.name)["project_type"] == pid
            if data["input_contract"].get("case_result_fields"):
                assert not panel.batch_enabled


def test_catalog_and_worker_respect_both_disabled_lists(monkeypatch):
    monkeypatch.setenv("REPORTGEN_DISABLED_PROJECT_TYPES", "lung_methylation")
    monkeypatch.setattr(settings, "disabled_project_types", "crc_301_msi")
    catalog = {panel.id: panel for panel in generation_catalog()}
    for pid in ("lung_methylation", "crc_301_msi"):
        assert not catalog[pid].available
        assert not catalog[pid].templates
        with pytest.raises(PanelReleaseDisabledError):
            _resolve(pid)
    assert _resolve("crc_35") == _resolve("crc_35_msi")


@pytest.mark.parametrize("pid,template", [
    (None, None), ("invalid", None), ("crc_35_msi", "crc_20_msi_draft_v1"),
    ("endometrial_29", "endometrial_29_golden_template_v0"),
    ("crc_35_msi", "templates/crc_35_msi_draft_v1.docx"),
])
def test_reject_invalid_project_or_template_pair(pid, template):
    with pytest.raises(PanelReleaseDisabledError):
        _resolve(pid, template)


@pytest.mark.parametrize("pid", ["ovarian_hrd", "solid_66_pdl1", "endometrial_29"])
def test_form_exposes_only_panels_own_case_results(pid):
    schema = get_clinical_form_schema(pid)
    fields = {f.key: f for group in schema.groups for f in group.fields}
    expected = set(_package(pid).input_contract["case_result_fields"])
    assert expected <= fields.keys()
    for key in expected:
        assert fields[key].default in (None, "")
    assert not {k for k in fields if k.startswith(("hrd_", "endo_"))} - expected


def test_vertical_sheet_provenance_zero_and_no_implicit_negative():
    source = ExcelDataSource(__file__, single_values={"样本编号": "A"}, table_data={
        "HRD": [{"字段": "样本编号", "值": "A"}, {"字段": "TAI", "值": 0}],
    })
    report = ReportData()
    map_optional_panel_fields(report, source, _package("ovarian_hrd"))
    assert report.get_field("hrd_tai_score") == 0
    assert report.get_field("hrd_status") == "未提供"
    assert report.metadata["optional_source_fields"]["hrd_tai_score"]["source_key"] == "HRD.TAI"
    assert not report.metadata["optional_source_fields"]["hrd_status"]["provided"]


@pytest.mark.parametrize("rows", [
    [{"HRD评分": 0}, {"HRD评分": 1}],
    [{"HRD评分": 0, "样本编号": "B"}],
    [{"HRD评分": 3}],
    [{"Key": "TAI", "Value": 2}, {"Key": "TAI", "Value": 9}],
])
def test_conflicting_case_or_sample_is_rejected(rows):
    source = ExcelDataSource(__file__, single_values={"样本编号": "A", "hrd_score": 0},
                             table_data={"HRD": rows})
    with pytest.raises(ValueError):
        map_optional_panel_fields(ReportData(), source, _package("ovarian_hrd"))


def test_membership_is_checked_against_explicit_gene_appendix():
    rows = [{"Gene_Symbol": gene, "ExistIn552": "Ⅱ类", "ExistInsmall6": 1}
            for gene in ("KRAS", "KIT")]
    source = ExcelDataSource(__file__, table_data={"Variations": rows})
    selected = scope_panel_excel(source, _package("solid_6"))
    assert selected.get_table_data("Variations") == [rows[0]]
    assert selected.metadata["panel_input_scope"]["tables"]["Variations"]["unverified_rows"] == 1
    assert len(source.get_table_data("Variations")) == 2


def test_pageref_cache_requires_a_complete_matching_contents_page():
    titles = ["第一部分 基本信息", "第二部分 结果"]
    assert _pages("封面\f目 录\n第一部分 基本信息 ... 1\n第二部分 结果 … 3", titles) == ["1", "3"]
    assert not _pages("目 录\n第一部分 基本信息 ... 1\f第二部分 结果 … 3", titles)


@pytest.mark.parametrize("pid,template,field", [
    ("crc_358_msi", "crc_358_msi_standard_v1", "receive_date"),
    ("lung_588_pdl1", "lung_588_pdl1_golden_template_v0", "pdl1_tps"),
])
def test_version_contract_is_bound_to_an_exact_nondefault_layout(pid, template, field):
    from reportgen.core.report_generator import ReportGenerator

    pkg = _package(pid)
    template_path = str(pkg.resolve_template_file(template))
    identity = ReportGenerator._template_identity(pkg, template_path)
    resolver = ReportGenerator._get_template_contract_spec
    alternate = resolver(pkg, identity)
    assert field in alternate["required_variables"]
    assert alternate["required_markers"] == pkg.template_contract["required_markers"]
    assert alternate.get("required_table_structures") == pkg.template_contract.get(
        "required_table_structures"
    )
    with pytest.raises(ValueError, match="不符"):
        resolver(pkg, {**identity, "sha256": "0" * 64})
    default = ReportGenerator._template_identity(pkg, str(pkg.resolve_template_file()))
    assert resolver(pkg, default) == pkg.template_contract
    assert field not in pkg.template_contract["required_variables"]


@pytest.mark.parametrize("pid", ["ovarian_hrd", "solid_66_pdl1", "endometrial_29"])
def test_batch_rejects_case_results_and_excludes_source_aliases(pid):
    from app.api.batch import _batch_generation_policy_error, _isolate_batch_case_fields

    assert _batch_generation_policy_error(pid)
    contract = _package(pid).input_contract
    values = {"project_name": "合成项目"}
    for key in contract["case_result_fields"]:
        values[key] = "case-private"
        for alias in contract["optional_source_fields"][key]:
            values[alias] = "case-private"
    assert _isolate_batch_case_fields(values, pid) == {"project_name": "合成项目"}
