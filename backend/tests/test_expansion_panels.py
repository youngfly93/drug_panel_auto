# ruff: noqa: E402
"""Contract, zero-hardcoding, detection, and E2E tests for Wave 1-3 expansion draft panels.

Covers all 19 multi-cancer expansion packages distilled under
``docs/spec_multi_cancer_panel_expansion_plan.md``:
- Wave 1 (Family B & C): crc_35_msi, crc_20_msi, ovarian_hrd
- Wave 2 (Family A): gastric_108_msi, gastric_358_msi, crc_166_msi, crc_208_msi,
  solid_733_msi, solid_733_pdl1_msi, solid_1350, solid_1350_pdl1_msi,
  solid_588, solid_588_pdl1, solid_150, lung_158_pdl1
- Wave 3 (Family D): solid_66_pdl1, solid_66, lung_20, solid_6
"""

from __future__ import annotations

import io
import json
import re
import sys
import zipfile
from pathlib import Path

import pandas as pd
import pytest
import yaml
from docxtpl import DocxTemplate
from jsonschema import Draft7Validator

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reportgen.core.enhancer_registry import get_panel_registry
from reportgen.core.project_detector import ProjectDetector
from reportgen.core.report_generator import ReportGenerator
from reportgen.panels.loader import PanelPackageLoader
from scripts.scan_hardcoded_literals import scan_docx

REVIEW_NOTICE = "报告组评审草稿（非临床交付）"

EXPANSION_PANELS: tuple[tuple[str, str], ...] = (
    # Wave 1
    ("crc_35_msi", "样本-结直肠癌35基因+MSI检测.xlsx"),
    ("crc_20_msi", "样本-结直肠癌靶向20基因+MSI检测.xlsx"),
    ("ovarian_hrd", "样本-卵巢癌HRD基因检测.xlsx"),
    # Wave 2
    ("gastric_108_msi", "样本-胃癌108基因+MSI检测.xlsx"),
    ("gastric_358_msi", "样本-胃癌358基因+MSI检测.xlsx"),
    ("crc_166_msi", "样本-结直肠癌166基因+MSI检测.xlsx"),
    ("crc_208_msi", "样本-结直肠癌208基因+MSI检测.xlsx"),
    ("solid_733_msi", "样本-实体瘤733基因+MSI检测.xlsx"),
    ("solid_733_pdl1_msi", "样本-实体瘤733基因+PD-L1+MSI检测.xlsx"),
    ("solid_1350", "样本-实体瘤1350基因检测.xlsx"),
    ("solid_1350_pdl1_msi", "样本-实体瘤1350基因+PD-L1+MSI检测.xlsx"),
    ("solid_588", "样本-肝癌588基因检测.xlsx"),
    ("solid_588_pdl1", "样本-胆管癌588基因+PD-L1检测.xlsx"),
    ("solid_150", "样本-胰腺癌150基因检测.xlsx"),
    ("lung_158_pdl1", "样本-肺癌158基因+PD-L1检测.xlsx"),
    # Wave 3
    ("solid_66_pdl1", "样本-头颈癌66基因+PD-L1检测.xlsx"),
    ("solid_66", "样本-胰腺癌66基因检测.xlsx"),
    ("lung_20", "样本-肺癌20基因检测.xlsx"),
    ("solid_6", "样本-胆管癌6基因+MSI检测.xlsx"),
)

PANEL_IDS = [pid for pid, _ in EXPANSION_PANELS]


def _read_all_xml(docx_source) -> str:
    with zipfile.ZipFile(docx_source) as zf:
        return "\n".join(
            zf.read(name).decode("utf-8", "ignore")
            for name in zf.namelist()
            if name.endswith((".xml", ".rels"))
        )


@pytest.mark.parametrize("panel_id", PANEL_IDS)
def test_expansion_panel_schema_registry_and_zero_hard_literals(panel_id: str) -> None:
    panel_dir = ROOT / "panels" / panel_id
    manifest_path = panel_dir / "panel.yaml"
    assert manifest_path.is_file(), f"Missing {manifest_path}"

    schema = json.loads((ROOT / "docs/schemas/panel.schema.json").read_text(encoding="utf-8"))
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    errors = list(Draft7Validator(schema).iter_errors(manifest))
    assert not errors, f"{panel_id} schema errors: {[e.message for e in errors]}"
    assert manifest["status"] == "draft"

    registry = get_panel_registry()
    assert registry.get(panel_id) is not None, f"{panel_id} not registered in PanelRegistry"

    pkg = PanelPackageLoader(project_root=ROOT).load(panel_id)
    tpl_path = pkg.resolve_template_file(pkg.default_template_id)
    assert tpl_path.is_file(), f"Missing default template: {tpl_path}"
    from docx import Document
    from scripts.build_expansion_draft_packages import PANEL_SPECS, extract_panel_gene_list
    assert manifest["derived_input"]["genes"] == extract_panel_gene_list(
        Document(tpl_path), PANEL_SPECS[panel_id].gene_count
    )

    xml_blob = _read_all_xml(tpl_path)
    assert not re.search(r"/Users/|/Volumes/|file:/|[A-Za-z]:\\", xml_blob)
    assert REVIEW_NOTICE in xml_blob, f"{panel_id} template missing non-clinical review notice"

    # A historical glossary explains the quoted term. A fixed case call is prohibited.
    from docx.oxml import parse_xml
    from docx.oxml.ns import qn
    with zipfile.ZipFile(tpl_path) as doc:
        body = parse_xml(doc.read("word/document.xml"))
        visible_text = "".join(t.text or "" for t in body.iter(qn("w:t")))
    assert "检测与复核签字　待复核" in visible_text
    assert "审核者" not in visible_text
    with zipfile.ZipFile(tpl_path) as package:
        assert not any(n.lower().endswith(".wdp") for n in package.namelist())
    blocks = list(body.find(qn("w:body")))
    pending = next(
        i for i, block in enumerate(blocks) if "检测与复核签字" in "".join(block.itertext())
    )
    for block in blocks[max(0, pending - 1):pending + 1]:
        for tag in ("w:drawing", "w:pict", "w:object"):
            assert not list(block.iter(qn(tag))), f"{panel_id}: historical signature in draft"
    if panel_id == "ovarian_hrd":
        assert "本稿未附本例 HRD 检测图" in visible_text
        assert "附图：" not in visible_text
    # Publication dates, software versions and approval dates have no
    # relationship to the reporting date on this specimen.
    for paragraph in body.iter(qn("w:p")):
        text = "".join(t.text or "" for t in paragraph.iter(qn("w:t")))
        if re.search(r"{{\s*report_date\b", text):
            assert re.search(r"报告(?:日期|时间)", text)
    if panel_id.startswith("solid_"):
        assert not re.search(
            r"(?:NCCN|CSCO)指南（20|癌相关重要基因变异及药物提示|肿瘤诊疗知识|癌诊疗知识",
            visible_text,
        )
    assert "未见突变" not in visible_text.replace("“未见突变”", "")
    for stale in ("未检出（待核对）", "未检出POLE基因热点突变", "姓名：未提供",
                  "未提供女士", "未提供先生", "为您精心定制的"):
        assert stale not in xml_blob
    scan = scan_docx(tpl_path, [])
    assert not scan.hard, (
        f"{panel_id} template has HARD hardcoded literals: "
        f"{[(m.kind, m.part, m.value) for m in scan.hard[:5]]}"
    )


@pytest.mark.parametrize("panel_id,sample_filename", EXPANSION_PANELS)
def test_expansion_panel_project_detection(panel_id: str, sample_filename: str) -> None:
    detector = ProjectDetector(config_dir=str(ROOT / "config"))
    result = detector.detect(sample_filename, None)
    assert result.get("project_type") == panel_id, (
        f"Expected {panel_id} for {sample_filename!r}, got {result}"
    )


@pytest.mark.parametrize("panel_id", PANEL_IDS)
def test_expansion_panel_docxtpl_render_two_case_isolation(panel_id: str) -> None:
    tpl_path = ROOT / "panels" / panel_id / "templates" / f"{panel_id}_draft_v1.docx"

    def render_case(name: str, sid: str, gene: str, locus: str) -> str:
        tpl = DocxTemplate(str(tpl_path))
        ctx = {
            "patient_name": name,
            "gender": "女",
            "age": "58",
            "sample_type": "组织",
            "sample_id": sid,
            "report_number": f"MLJY-{sid}",
            "clinical_diagnosis": "恶性肿瘤",
            "project_name": panel_id,
            "report_date": "2026-11-30",
            "receive_date": "2026-11-25",
            "msi_summary": "MSS",
            "msi_detail_sentence": "微卫星稳定（MSS）。",
            "tmb_summary": "5.2 muts/Mb",
            "tmb_detail_sentence": "TMB=5.2 muts/Mb。",
            "drug_related_count": "1",
            "hrd_status": "阳性",
            "hrd_score": "56",
            "hrd_tai_score": "18",
            "hrd_lst_score": "20",
            "hrd_loh_score": "18",
            "variants_2_1": [
                {
                    "gene": gene,
                    "transcript": "NM_000546.6",
                    "chr": "17",
                    "exon": "EX5",
                    "locus": locus,
                    "var_type_cn": "点突变",
                    "clinical_significance": "II类",
                    "tier": "II类",
                    "af_pct": "35.0",
                    "benefit_drugs": "--",
                    "caution_drugs": "--",
                }
            ],
            "targeted_drug_tips": [
                {"gene": gene, "variant_site": locus, "benefit_drugs": "--", "caution_drugs": "--"}
            ],
            "nccn_results": [],
            "immune_positive_results": [],
            "immune_negative_results": [],
            "immune_hyperprogression_results": [],
        }
        tpl.render(ctx)
        buf = io.BytesIO()
        tpl.save(buf)
        buf.seek(0)
        return _read_all_xml(buf)

    xml_a = render_case("隔离测试甲", "ISO0001A", "KRAS", "c.35G>A")
    xml_b = render_case("隔离测试乙", "ISO0002B", "TP53", "c.524G>A")

    assert "隔离测试甲" in xml_a and "c.35G&gt;A" in xml_a
    assert "隔离测试乙" in xml_b and "c.524G&gt;A" in xml_b
    assert "隔离测试乙" not in xml_a and "ISO0002B" not in xml_a
    assert "隔离测试甲" not in xml_b and "ISO0001A" not in xml_b
    assert "{{" not in xml_a and "{%" not in xml_a
    assert "{{" not in xml_b and "{%" not in xml_b


def _write_synthetic_workbook(
    path: Path, *, name: str, sid: str, diag: str, proj: str, membership_col: str | None
) -> None:
    meta = pd.DataFrame(
        [
            {
                "患者姓名": name,
                "样本编号": sid,
                "报告编号": f"MLJY-{sid}",
                "性别": "男",
                "年龄": 60,
                "临床诊断": diag,
                "肿瘤类型": diag,
                "样本类型": "组织",
                "取材手段": "手术",
                "取材部位": "肿瘤组织",
                "项目名称": proj,
                "检测项目": proj,
                "送检日期": "2026-11-20",
                "报告日期": "2026-11-30",
                "检测方法": "NGS高通量测序",
            }
        ]
    )
    var_row = {
        "Gene_Symbol": "TP53",
        "Transcript": "NM_000546.6",
        "Chr": "17",
        "ExIn_ID": "EX5",
        "cHGVS": "c.524G>A",
        "pHGVS_S": "p.R175H",
        "Freq(%)": 41.2,
        "Function": "Missense",
        "ExistIn552": "Ⅱ类",
        "CLNSIG": "Pathogenic",
    }
    if membership_col:
        var_row[membership_col] = "1"
    if proj == "solid_6":
        var_row.update(Gene_Symbol="KRAS", Transcript="NM_004985.5", Chr="12", ExIn_ID="EX2",
                       cHGVS="c.35G>A", pHGVS_S="p.G12D")
    variations = pd.DataFrame([var_row])
    if membership_col:
        # Same gene/class with an explicit non-member flag. Only the first locus belongs.
        variations = pd.DataFrame([var_row, {**var_row, membership_col: "0", "cHGVS": "c.800T>C",
                                            "pHGVS_S": "p.L267P"}])
    msisensor = pd.DataFrame(
        [["control", 1000, 3, 0.3, "MSS"], ["tumor", 1000, 6, 0.6, "MSS"]],
        columns=["Sample", "Total", "Unstable", "Percent", "Status"],
    )
    tmb = pd.DataFrame([
        ["TCGA fit", None, None, None],
        ["SampleTP", "Var_num", "Bed_size", "TMB"],
        ["tissue", 48, 10_000_000, 4.8],
    ])
    qc = pd.DataFrame([["Q30", 95.5], ["Coverage", 99.0], ["Average sequencing depth", 1200]])
    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        meta.to_excel(writer, sheet_name="Meta", index=False)
        variations.to_excel(writer, sheet_name="Variations", index=False)
        msisensor.to_excel(writer, sheet_name="Msisensor", index=False)
        tmb.to_excel(writer, sheet_name="TMB", index=False, header=False)
        qc.to_excel(writer, sheet_name="QC", index=False, header=False)

        if proj == "ovarian_hrd":
            pd.DataFrame([{"HRD评分": 56, "HRD状态": "复测标记", "TAI": 0, "LOH": 18,
                           "LST": 20, "BRCA1变异来源": "来源测试"}]).to_excel(
                writer, sheet_name="HRD", index=False)
        if "_pdl1" in proj:
            result = {"PD-L1 TPS": "<1%", "PD-L1 CPS": 0, "PD-L1结果": "专项结果测试"}
            pd.DataFrame([result]).to_excel(
                writer, sheet_name="PD-L1", index=False)


@pytest.mark.parametrize("panel_id", PANEL_IDS)
def test_expansion_excel_to_word(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    panel_id: str,
) -> None:
    package = get_panel_registry().get(panel_id).package
    membership_col = package.raw.get("derived_input", {}).get("membership_column")
    diag = {"crc": "结直肠癌", "gastric": "胃癌", "lung": "肺癌", "ovarian": "卵巢癌"}.get(
        panel_id.split("_")[0], "胆管癌"
    )
    monkeypatch.setenv("REPORTGEN_SKIP_FINAL_LO_REFRESH", "1")
    xlsx = tmp_path / f"{panel_id}.xlsx"
    _write_synthetic_workbook(
        xlsx,
        name="四族联调患者",
        sid=f"E2E{panel_id[:6].upper()}",
        diag=diag,
        proj=panel_id,
        membership_col=membership_col,
    )
    tpl = ROOT / "panels" / panel_id / "templates" / f"{panel_id}_draft_v1.docx"
    gen = ReportGenerator(
        config_dir=str(ROOT / "config"),
        template_dir=str(ROOT / "templates"),
        log_level="ERROR",
    )
    res = gen.generate(
        excel_file=str(xlsx),
        template_file=str(tpl),
        output_dir=str(tmp_path / "out"),
        output_filename=f"{panel_id}_out.docx",
        strict_mode=False,
        template_contract_mode="fail",
        project_type=panel_id,
        project_name=package.display_name,
    )
    assert res.get("success") is True, f"{panel_id} generation failed: {res.get('errors')}"
    preview = gen.preview(
        excel_data=gen.excel_reader.read(str(xlsx)), template_file=str(tpl),
        project_type=panel_id, project_name=package.display_name,
    )
    assert preview["case_result"] == res["case_result"] == res["qa_report"]["case_result"]
    for section in ("variants", "drugs", "biomarkers", "template"):
        assert preview[section] == res["report_summary"][section]
    out_path = Path(res["output_file"])
    assert out_path.is_file()
    blob = _read_all_xml(out_path)
    assert REVIEW_NOTICE in blob
    assert "四族联调患者" in blob
    assert "{{" not in blob and "{%" not in blob

    assert res["template_identity"]["template_id"] == package.default_template_id
    qa = res["qa_report"]
    assert qa["status"] == "WARN", [(i["code"], i.get("message")) for i in qa["issues"]]
    assert qa["checks"]["template_contract"]["status"] == "PASS"
    assert qa["checks"]["toc_page_numbers"]["status"] == "PASS"
    assert f"E2E{panel_id[:6].upper()}" in blob
    assert qa["checks"]["draft_review"]["clinical_delivery"] is False
    assert "DRAFT_REVIEW_ONLY" in {issue["code"] for issue in qa["issues"]}
    assert ("c.35G&gt;A" if panel_id == "solid_6" else "c.524G&gt;A") in blob
    with zipfile.ZipFile(out_path) as doc:
        from docx.oxml import parse_xml
        from docx.oxml.ns import qn
        body = parse_xml(doc.read("word/document.xml"))
        full_text = "".join(t.text or "" for t in body.iter(qn("w:t")))
    assert "四族联调患者" in full_text.split("报告导读")[0]
    for cell in body.iter(qn("w:tc")):
        value = "".join(t.text or "" for t in cell.iter(qn("w:t"))).strip()
        assert value not in {"未检出", "未检出有害变异"}, (panel_id, value)
    if not panel_id.startswith("crc_"):
        assert "结肠癌患者中检测TP53" not in full_text
    if "本次共检出体细胞变异" in full_text:
        assert "本次共检出体细胞变异：1个" in full_text
    assert "c.800T" not in blob
    if panel_id == "ovarian_hrd":
        assert "复测标记" in blob and "来源测试" in blob and "TAI=0" in full_text
    if "_pdl1" in panel_id:
        assert "专项结果测试" in blob and "&lt;1%" in blob
