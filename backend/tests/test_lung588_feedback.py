"""Source integrity and layout regression for the lung 588 pilot, synthetic data only."""
from __future__ import annotations

import hashlib
import io
import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from docx import Document
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from openpyxl import Workbook
from reportgen.core.processors.lung_final import (
    _restore_template_emphasis,
    check_pdl1_boxes,
    clean_pdl1_boxes,
    finish_layout,
    prepare_layout,
    remove_repeated_drugs,
)
from reportgen.core.qa_report import build_docx_qa_report
from reportgen.core.report_generator import (
    apply_final_report_display_fields,
    apply_pdl1_display_fields,
)
from reportgen.core.report_summary import build_report_summary
from reportgen.core.template_renderer import TemplateRenderer
from reportgen.models.report_data import ReportData
from reportgen.rules.lung_final import (
    apply_ct1000_detail,
    apply_lung_final_layout,
    apply_report_group_part3,
)
from reportgen.rules.part3 import apply_part3_cross_cancer_policy
from reportgen.rules.pdl1 import apply_ihc_record
from reportgen.rules.schema import load_rule_yaml

from app.api import report as report_api
from app.models.task import Task
from app.services.ihc_workbook import import_ihc_workbook

from .test_stateless_report_endpoints import FakeBridge, _client

ROOT = Path(__file__).resolve().parents[2]
PANEL = "lung_588_pdl1"
TEMPLATE = ROOT / "panels" / PANEL / "templates" / f"{PANEL}_final_v2.docx"
HEADERS = ["送检编号", "检测项目", "PD-L1检测结果", "抗体克隆号", "实验室编号", "报告日期"]
RECORD = ["MLJY-ZZ000777", "PD-L1", "TPS＜1%，CPS=1，阴性", "22C3", "DEMO", date(2026, 1, 2)]


def _workbook(*rows, headers=HEADERS):
    stream = io.BytesIO()
    book = Workbook()
    book.active.append(["送样登记"])
    book.active.append(headers)
    for row in rows:
        book.active.append(row)
    book.save(stream)
    book.close()
    return stream.getvalue()


def _read(raw, form=None, ngs_values=None, project=PANEL):
    return import_ihc_workbook(
        SimpleNamespace(filename="input.xlsx", file=io.BytesIO(raw)),
        filename="ZZ000777.xlsx", form=form or {}, project_type=project, ngs_values=ngs_values,
    )


def test_record_has_source_coordinates_without_neighbor_data():
    raw = _workbook(["ZZ000778", "PD-L1", "TPS 65%, CPS 70, 阳性", "SP263", "OTHER"],
                    ["ZZ000777", "其他", "不适用"], RECORD)
    form = _read(raw, {"sample_id": "zz000777", "pdl1_tps": "<1%"})
    source = form["_ihc_record"]
    assert (source["sheet"], source["row"], source["clone"]) == (1, 5, "22C3")
    assert source["sha256"] == hashlib.sha256(raw).hexdigest()
    assert "OTHER" not in str(form)
    assert form["pdl1_source_record_date"] == "2026-01-02"
    data = ReportData()
    for key in source["fields"]:
        data.set_field(key, form[key])
    apply_ihc_record(data, source)
    apply_pdl1_display_fields(data)
    apply_final_report_display_fields(data)
    summary = build_report_summary(report_data=data, project_type=PANEL)
    assert summary["ihc"] == {
        "clone": "22C3", "tps": "＜1%", "cps": "1", "result": "阴性",
        "source": "ihc_workbook", "sheet": 1, "row": 5,
    }
    assert data.get_field("pdl1_use_reviewed_grading") is False
    assert "匹配度可能" not in data.get_field("pdl1_comprehensive_analysis")


@pytest.mark.parametrize(("diagnosis", "state"), [
    ("肺 癌", "consistent"), ("肺腺癌", "conflict"), ("--", "missing"),
])
def test_diagnosis_compares_only_same_record_without_overwriting_form(tmp_path, diagnosis, state):
    from reportgen.core.case_result import source_states

    raw = _workbook(["ZZ000778", *RECORD[1:], "邻行不应展示"], [*RECORD, "肺癌"],
                    headers=[*HEADERS, "临床诊断"])
    form = _read(raw, {"clinical_diagnosis": diagnosis})
    assert form["clinical_diagnosis"] == diagnosis
    data = ReportData()
    data.set_field("clinical_diagnosis", diagnosis)
    apply_ihc_record(data, form["_ihc_record"])
    apply_lung_final_layout(data, base_path=str(ROOT))
    summary = build_report_summary(report_data=data, project_type=PANEL)
    review = summary["diagnosis_review"]
    assert (review["ihc"], review["sheet"], review["row"]) == ("肺癌", 1, 4)
    assert review["state"] == source_states(data)["clinical_diagnosis"]["state"] == state
    assert "邻行不应展示" not in str(summary)
    display = TemplateRenderer(log_level="ERROR").build_context(data)["clinical_diagnosis"]
    assert data.get_field("clinical_diagnosis") == diagnosis
    assert ("送样表" in display) == (state != "consistent")
    assert "未提供完整的检测方案" in data.get_field("pdl1_classification_notice")
    path = tmp_path / "example.docx"
    Document().save(path)
    qa = build_docx_qa_report(output_file=str(path), report_data=data, project_type=PANEL)
    assert "diagnosis" not in qa["checks"]["ihc_source"]["record"]
    assert qa["checks"]["diagnosis_sources"]["state"] == state
    codes = {i["code"] for i in qa["issues"]}
    assert ("DIAGNOSIS_SOURCE_REVIEW" in codes) == (state != "consistent")
    # 检测方案未审定：QA 提示保留（固定段落展示与方案审定分开）。
    assert "PDL1_ASSAY_REVIEW" in codes


@pytest.mark.parametrize(("clinical", "ihc", "shown", "state"), [
    ("肺癌", "肺腺癌", "肺腺癌", "refined"),
    ("肺癌", "肺鳞状细胞癌", "肺鳞状细胞癌", "refined"),
    ("肺鳞癌", "肺腺癌", "肺鳞癌（与送样表不一致，待复核）", "conflict"),
    ("肺癌", "乳腺癌", "肺癌（与送样表不一致，待复核）", "conflict"),
    ("肺癌", "肺部转移，原发乳腺癌", "肺癌（与送样表不一致，待复核）", "conflict"),
    ("肺癌", "肺癌待排", "肺癌（与送样表不一致，待复核）", "conflict"),
])
def test_generic_lung_diagnosis_takes_ihc_subtype(tmp_path, clinical, ihc, shown, state):
    """报告组 12-09 修改版：临床只写“肺癌”时，仅采用送样表中明确的肺癌病理亚型。"""
    raw = _workbook([*RECORD, ihc], headers=[*HEADERS, "临床诊断"])
    form = _read(raw, {"clinical_diagnosis": clinical})
    data = ReportData()
    data.set_field("clinical_diagnosis", clinical)
    apply_ihc_record(data, form["_ihc_record"])
    apply_lung_final_layout(data, base_path=str(ROOT))
    assert TemplateRenderer(log_level="ERROR").build_context(data)["clinical_diagnosis"] == shown
    review = data.get_field("diagnosis_review")
    assert review["state"] == state
    # 原始临床填写值保留，展示值另存。
    assert data.get_field("clinical_diagnosis") == review["clinical"] == clinical
    assert review.get("display") == (ihc if state == "refined" else None)
    path = tmp_path / "example.docx"
    Document().save(path)
    qa = build_docx_qa_report(output_file=str(path), report_data=data, project_type=PANEL)
    codes = {i["code"] for i in qa["issues"]}
    assert ("DIAGNOSIS_SOURCE_REVIEW" in codes) == (state == "conflict")
    assert "diagnosis" not in qa["checks"]["ihc_source"]["record"]


@pytest.mark.parametrize(("clone", "result", "hint"), [
    ("22C3", "TPS＜1%，CPS=1，阴性", None),
    ("22C3", "TPS 60%，CPS=70，阳性", None),
    ("SP263", "TPS＜1%，CPS=1，阴性", None),
    ("", "TPS＜1%，CPS=1，阴性", None),
])
def test_pdl1_fixed_text_transcription_and_match_hint_are_separate(tmp_path, clone, result, hint):
    """第 23 条：固定段落总展示；匹配度提示只在送样表克隆获准时生成；方案审定标记不变。"""
    from reportgen.panels.loader import load_panel_package

    raw = _workbook([*RECORD[:2], result, clone, *RECORD[4:]])
    form = _read(raw)
    data = ReportData()
    for key in form["_ihc_record"]["fields"]:
        data.set_field(key, form[key])
    apply_ihc_record(data, form["_ihc_record"])
    apply_pdl1_display_fields(data)
    apply_final_report_display_fields(data)
    package = load_panel_package(PANEL, project_root=ROOT)
    apply_lung_final_layout(data, base_path=str(ROOT), panel_package=package)
    analysis = data.get_field("pdl1_comprehensive_analysis")
    assert data.get_field("pdl1_use_reviewed_grading") is True
    assert data.get_field("pdl1_assay_reviewed") is False
    if hint:
        assert hint in analysis
        assert data.get_field("pdl1_match_hint_basis")["clone"] == clone
    else:
        assert "匹配度" not in analysis
        assert data.get_field("pdl1_result") in analysis
        assert data.get_field("pdl1_match_hint_basis") is None
    path = tmp_path / "example.docx"
    Document().save(path)
    qa = build_docx_qa_report(output_file=str(path), report_data=data, project_type=PANEL)
    assert qa["checks"]["pdl1_assay_review"]["mode"] == (
        "clone_match_hint" if hint else "transcription_only"
    )
    assert "PDL1_ASSAY_REVIEW" in {i["code"] for i in qa["issues"]}


@pytest.mark.parametrize(("result", "phrase"), [
    ("阴性", "匹配度可能较低"), ("阳性", "匹配度可能较高"),
    ("阳性（低表达）", "匹配度可能较高"), ("阳性（高表达）", "匹配度可能较高"),
])
def test_pdl1_match_analysis_follows_original_grade(result, phrase):
    from reportgen.core.report_generator import pdl1_match_analysis

    assert phrase in pdl1_match_analysis(result)


def test_clinical_form_and_ihc_agree_but_original_excel_differs(tmp_path):
    raw = _workbook([*RECORD, "诊断甲"], headers=[*HEADERS, "临床诊断"])
    form = _read(raw, {"clinical_diagnosis": "诊断甲"},
                 ngs_values={"临床诊断": "诊断乙", "PD-L1 TPS": "<1", "CPS": 1})
    data = ReportData()
    data.set_field("clinical_diagnosis", form["clinical_diagnosis"])
    apply_ihc_record(data, form["_ihc_record"])
    apply_lung_final_layout(data, base_path=str(ROOT))
    review = data.get_field("diagnosis_review")
    assert review["state"] == "conflict" and review["ngs"] == ["诊断乙"]
    path = tmp_path / "example.docx"
    Document().save(path)
    qa = build_docx_qa_report(output_file=str(path), report_data=data, project_type=PANEL)
    assert "诊断乙" not in str(qa["checks"]["ihc_source"])


@pytest.mark.parametrize("other", [{"TPS": 1}, {"PD-L1 CPS": 0}, {"PD-L1结果": "阳性"}])
def test_main_excel_compared_before_web_overrides(other):
    with pytest.raises(ValueError, match="主 Excel"):
        _read(_workbook(RECORD), ngs_values=other)


def test_ambiguous_diagnosis_column_and_absent_diagnosis():
    with pytest.raises(ValueError, match="重复列"):
        _read(_workbook([*RECORD, "甲", "乙"], headers=[*HEADERS, "临床诊断", "临床 诊断"]))
    data = ReportData()
    apply_ihc_record(data, _read(_workbook(RECORD))["_ihc_record"])
    apply_lung_final_layout(data, base_path=str(ROOT))
    assert not data.get_field("diagnosis_review")


@pytest.mark.parametrize("sample", ["石蜡包埋组织,外周血", "石蜡包埋组织， 外周血", "组织、外周血"])
def test_display_preserves_specimen_and_limits_chemo_change_to_list(sample):
    data = ReportData()
    data.set_field("sample_type", sample)
    data.set_table("chemotherapy_summary_rows", [
        {"summary": "方案有甲", "summary_list": "有甲、乙"}, {"summary_list": "暂无"},
    ])
    apply_lung_final_layout(data, base_path=str(ROOT))
    assert data.get_field("sample_type") == sample
    view = TemplateRenderer(log_level="ERROR").build_context(data)
    assert view["sample_type"] == "组织、血液"
    assert view["chemotherapy_summary_rows"] == [
        {"summary": "方案有甲", "summary_list": "甲、乙"}, {"summary_list": "暂无"},
    ]


def test_no_static_pdl1_advice_in_either_word_branch(tmp_path):
    doc = Document(TEMPLATE)
    clean_pdl1_boxes(doc)
    clean_pdl1_boxes(doc)
    expected = "未提供来源记录。"
    boxes = []
    for box in doc.element.iter(qn("w:txbxContent")):
        for child in box.findall(qn("w:p")):
            p = Paragraph(child, doc)
            if "综合分析结果：" in p.text:
                boxes.append(box)
                p.text = "综合分析结果：" + expected
    assert len(boxes) == 2
    assert check_pdl1_boxes(doc, expected)["status"] == "PASS"
    assert check_pdl1_boxes(doc, "另一个病例")["status"] == "FAIL"
    extra = doc.add_paragraph("根据该样本PD-L1表达检测结果，匹配度可能较低。")
    boxes[-1].append(extra._p)
    data = ReportData()
    data.set_table("targeted_summary_rows", [])
    data.set_field("pdl1_comprehensive_analysis", expected)
    path = tmp_path / "tampered.docx"
    doc.save(path)
    qa = build_docx_qa_report(output_file=str(path), report_data=data, project_type=PANEL)
    assert any(i["code"] == "PDL1_NOTICE_MISMATCH" and i["level"] == "error" for i in qa["issues"])
    boxes[-1].getparent().remove(boxes[-1])
    assert check_pdl1_boxes(doc, expected)["status"] == "FAIL"


@pytest.mark.parametrize("invalid", [
    "TPS>100%, CPS=1, 阴性", "TPS<0%, CPS=1, 阴性", "TPS=0%, CPS=101, 阴性",
    "TPS 0%，CPS 0", "TPS 10%，CPS 20，待审",
])
def test_invalid_results_do_not_become_zero_or_an_inferred_grade(invalid):
    with pytest.raises(ValueError):
        _read(_workbook([*RECORD[:2], invalid]))


@pytest.mark.parametrize("form", [
    {"sample_id": "ZZ000776"}, {"pdl1_result": "阳性"}, {"pdl1_tps": 0},
    {"pdl1_source_record_id": "different"},
])
def test_conflicting_inputs_fail_closed(form):
    with pytest.raises(ValueError):
        _read(_workbook(RECORD), form)


def test_ambiguous_headers_samples_and_wrong_panel_are_rejected():
    for raw in (
        _workbook(RECORD, RECORD), _workbook(["ZZ000778", *RECORD[1:]]),
        _workbook(RECORD, headers=[*HEADERS, "PDL1检测结果"]), b"invalid",
    ):
        with pytest.raises(ValueError):
            _read(raw)
    with pytest.raises(ValueError, match="冲突"):
        _read(_workbook(RECORD), ngs_values={"送检编号": "ZZ000778"})
    with pytest.raises(ValueError, match="仅适用于"):
        _read(_workbook(RECORD), project="lung_329_pdl1")


def test_zero_ungraded_positive_and_unreported_clone_remain_distinct():
    record = _read(_workbook([*RECORD[:2], "TPS=0%；CPS=0；阳性"]))
    assert record["pdl1_result"] == "阳性" and not record["_ihc_record"]["clone"]
    data = ReportData()
    for key in ("pdl1_tps", "pdl1_cps"):
        data.set_field(key, 0)
    data.set_field("pdl1_result", "阴性")
    apply_pdl1_display_fields(data)
    apply_final_report_display_fields(data)
    summary = build_report_summary(report_data=data, project_type=PANEL)
    assert (summary["ihc"]["tps"], summary["ihc"]["cps"]) == ("0%", "0")
    assert summary["ihc"]["source"] == "form"
    assert summary["ihc"]["clone"] == "未提供"


@pytest.mark.parametrize(("loci", "values", "expected"), [
    ("ABC", ["HOM"] * 3, "纯合"), ("ABC", ["HET"] * 3, "杂合"),
    ("ABC", ["HET", "HOM", "HET"], "部分纯合"), ("AB", ["HET"] * 2, "待核对"),
    ("ABA", ["HET"] * 3, "待核对"), ("ABC", ["HET", "HOM", "?"], "待核对"),
    ("", [], "未提供"),
])
def test_hla_requires_a_b_c(loci, values, expected):
    data = ReportData()
    data.set_table("hla", [
        {"Locus": f"HLA-{locus}", "Zygosity": value} for locus, value in zip(loci, values)
    ])
    apply_final_report_display_fields(data)
    assert data.get_field("hla_overall_zygosity") == expected
    assert len(data.get_table("hla_display_rows")) == len(values)


def test_detected_without_rule_is_displayed_without_increasing_drug_counts():
    data = ReportData()
    data.set_field("sample_type", "石蜡包埋组织/外周血")
    data.set_field("drug_related_count", 2)
    variants = [
        {"gene": gene, "gene_class": grade, "frequency": freq, "locus": f"c.{n}A>T",
         "benefit_drugs": "--", "caution_drugs": "--"}
        for n, (gene, grade, freq) in enumerate([
            ("X", "Ⅰ类", 45), ("Y", "Ⅱ类", 32), ("Z", "Ⅲ类", 10), ("W", "Ⅰ类", 1)
        ], 1)
    ]
    variants[0]["benefit_drugs"] = "阿法替尼（C）"
    variants[-1]["caution_drugs"] = "合成药物(A)"
    data.set_table("variants_2_1", variants)
    data.set_table("all_variants", variants)
    data.set_table("targeted_drug_tips", [variants[0], variants[-1]])
    apply_lung_final_layout(data, base_path=str(ROOT))
    assert data.get_table("variants_2_1")[0]["gene"] == "W"
    assert data.get_field("targeted_drug_brand_summary") == "阿法替尼[吉泰瑞]。"
    assert data.get_field("sample_type") == "石蜡包埋组织/外周血"
    summary = build_report_summary(report_data=data, project_type=PANEL)
    assert summary["patient"]["sample_type"] == "组织/外周血"
    assert summary["drugs"]["targeted_count"] == 2
    assert summary["drugs"]["displayed_variant_count"] == 3
    assert [gap["gene"] for gap in summary["targeted_evidence_gaps"]] == ["Y"]
    view = TemplateRenderer(log_level="ERROR").build_context(data)
    assert [r["gene"] for r in view["targeted_drug_tips"]] == ["W", "X", "Y"]
    assert len(data.get_table("targeted_drug_tips")) == 2


def test_only_section_22_removes_whole_drug_rows():
    doc = Document(TEMPLATE)
    doc.tables[3].rows[1].cells[-1].text = "常用药物：#依沃西单抗"
    ctx = {"targeted_summary_rows": [
        {"benefit_drugs": "安罗替尼（C）+贝伐珠单抗（C）", "caution_drugs": "Ramucirumab(A)"},
        {"benefit_drugs": "阿帕替尼类似物（D）", "caution_drugs": "帕博利珠单抗（B）"},
    ]}
    before = [row.cells[0].text for row in doc.tables[9].rows]
    assert len(remove_repeated_drugs(doc, ctx)) == 4
    assert len(doc.tables[6].rows) == 4
    assert "阿帕替尼" in doc.tables[6].rows[1].cells[0].text
    assert [row.cells[0].text for row in doc.tables[9].rows] == before


def test_cover_watermark_and_brand_font_survive_run_splitting(tmp_path):
    doc = Document(TEMPLATE)
    for p in doc.element.iter(qn("w:txbxContent")):
        for child in p.findall(qn("w:p")):
            line = Paragraph(child, doc)
            if line.text.startswith("尊敬的"):
                line.text = "尊敬的   合"
                line.add_run("成甲   先生：").underline = True
    prepare_layout(doc, {"targeted_summary_rows": []})
    path = tmp_path / "review.docx"
    doc.save(path)
    finish_layout(path, TemplateRenderer(log_level="ERROR"), TEMPLATE)
    rendered = Document(path)
    heading = next(p for p in rendered.paragraphs if p.text.strip() == "第二部分：检测结果")
    assert heading.paragraph_format.page_break_before and heading.paragraph_format.keep_with_next
    letters = []
    for box in rendered.element.iter(qn("w:txbxContent")):
        for child in box.findall(qn("w:p")):
            line = Paragraph(child, rendered)
            if line.text.startswith(("尊敬的", "您好", "感谢您选择本机构")):
                letters.append("".join(r.text for r in line.runs if r.underline))
    assert letters == ["合成甲", "", "肺癌588基因+PD-L1"] * 2
    assert all(rendered.paragraphs[i].runs[-1].underline for i in range(17, 21))
    for i in (87, 95):
        assert rendered.paragraphs[i].runs[-1].bold
        assert rendered.paragraphs[i].runs[-1].font.name == "微软雅黑"
    watermark = './/wp:docPr[starts-with(@name,"WordPictureWatermark")]'
    assert not rendered.sections[0].header._element.xpath(watermark)
    assert rendered.sections[3].header._element.xpath(watermark)


def test_server_receipt_replayed_in_preview_sync_and_queue(tmp_path, monkeypatch):
    bridge = FakeBridge()
    bridge.detect_result = {
        "project_type": PANEL, "project_name": "肺癌588基因+PD-L1",
        "detected": True, "confidence": 1.0,
    }
    read_excel = bridge.read_excel

    def read(*args, **kwargs):
        source = read_excel(*args, **kwargs)
        source.single_values = {"送检编号": "ZZ000777"}
        return source

    monkeypatch.setattr(bridge, "read_excel", read)
    seen = []
    monkeypatch.setattr(bridge, "build_preview_summary",
                        lambda **kw: seen.append(kw["clinical_info"]) or {"preview": True})
    monkeypatch.setattr(report_api, "submit_generation_job", lambda *a, **kw: None)
    form = {
        "project_type": PANEL, "project_name": "肺癌588基因+PD-L1",
        "clinical_info": json.dumps({"sample_id": "ZZ000777", "patient_name": "合成",
                                     "_ihc_record": {"clone": "untrusted"}}),
    }
    files = {"file": ("ZZ000777.xlsx", b"placeholder")}
    with _client(tmp_path, monkeypatch, bridge=bridge) as client:
        def post(route):
            return client.post("/api/v1/reports/" + route, data=form, files=files)

        assert post("preview-file").status_code == 200
        assert "_ihc_record" not in seen[-1]
        files["pdl1_workbook"] = ("sample.xlsx", _workbook(RECORD, RECORD))
        assert post("preview-file").status_code == 422
        files["pdl1_workbook"] = ("sample.xlsx", _workbook(RECORD))
        assert post("preview-file").status_code == 200
        preview = seen[-1]["_ihc_record"]
        assert preview["clone"] == "22C3"
        queued = post("generate-file-async")
        assert queued.status_code == 200
        with report_api.SessionLocal() as db:
            task = db.query(Task).filter_by(id=queued.json()["data"]["task_id"]).one()
            payload = json.loads(Path(task.context_json_path).read_text())["clinical_payload"]
            assert payload["_ihc_record"] == preview
        assert post("generate-file").status_code == 200
        assert bridge.last_generate_kwargs["clinical_info"]["_ihc_record"] == preview



def test_fixed_reference_revision_is_template_scoped_and_fusion_requires_source(tmp_path):
    from reportgen.core.template_bridge_358 import (
        _build_nccn_and_immune_fields,
        load_panel_config,
    )
    from reportgen.models.excel_data import ExcelDataSource
    from reportgen.panels.loader import load_panel_package

    def config(panel, template):
        return load_panel_config(
            base_path=str(ROOT), panel_package=load_panel_package(panel, project_root=ROOT),
            template_id=template,
        )

    assert len(config(PANEL, "").lung_guideline_drug_rows) == 10
    assert len(config("lung_329_pdl1", TEMPLATE.stem).lung_guideline_drug_rows) == 10
    current = config(PANEL, TEMPLATE.stem)
    assert len(current.lung_guideline_drug_rows) == 12
    fields = {row["key"]: row for row in current.lung_guideline_drug_rows}
    # The right-hand side of feedback image 11 ends partway through KRAS.
    visible = {
        "ALK": ("阿来替尼 布格替尼 塞瑞替尼 恩沙替尼 克唑替尼 洛拉替尼 "
                "伊鲁阿克 依奉阿克 地罗阿克 康特替尼 Neladalkib"),
        "ROS1": "克唑替尼 恩曲替尼 洛拉替尼 瑞普替尼 安奈克替尼 他雷替尼 Zidesamtinib",
        "BRAF": "曲美替尼+达拉非尼 维莫非尼 达拉非尼 贝美替尼+康奈非尼",
        # 以下三行按 12-09 修改版终稿 Word 原件逐字核对。
        "KRAS": ("索托拉西布 阿达格拉西布 索西美雷塞 氟泽雷塞 格索雷塞 戈来雷塞 "
                 "阿法替尼 厄洛替尼 达可替尼 吉非替尼 奥希替尼 Daraxonrasib"),
        "NTRK123": "拉罗替尼 恩曲替尼 瑞普替尼 佐来曲替尼 安瑞曲替尼",
        "FGFR123": "厄达替尼",
    }
    for gene, expected in visible.items():
        assert fields[gene]["drugs"].split() == expected.split()
    assert fields["FGFR123"]["display"] == "FGFR1/2/3"
    assert fields["EGFR"]["drugs"].splitlines()[-1] == "甲磺酸氘申艾替尼"
    assert "氟申" not in fields["EGFR"]["drugs"]
    assert fields["NRG1"]["clinical_note"] == (
        "非小细胞肺癌NCCN推荐对NRG1基因融合进行检测。"
        "美国FDA加速批准泽妥珠单抗用于既往系统治疗期间或之后进展的NRG1基因融合阳性晚期、不可切除或转移性非小细胞肺癌。具体用药需核对当地获批适应证。"
    )
    for key, term in (
        ("ALK", "Neladalkib"), ("ALK", "康特替尼"), ("NRG1", "泽妥珠单抗"),
        ("EGFR", "甲磺酸氘申艾替尼"), ("ROS1", "Zidesamtinib"), ("ERBB2", "塞伐艾替尼"),
        ("KRAS", "索西美雷塞"), ("MET_EGFR_JOINT", "赛沃替尼+奥希替尼"),
    ):
        assert term in fields[key]["drugs"]
    path = tmp_path / "synthetic.xlsx"
    path.write_bytes(b"synthetic")
    for pair, expected in ((None, "未提供可核对的融合记录"), ("ALK", "未见融合变异"),
                           ("NRG1", "融合:DEMO-NRG1")):
        excel = ExcelDataSource(
            file_path=str(path),
            table_data={"Fusion": [{"gene1": "DEMO", "gene2": pair}]} if pair else {},
            sheet_names=["Fusion"] if pair else [],
        )
        data = ReportData()
        _build_nccn_and_immune_fields(data, [], excel, panel_config=current)
        observed = next(
            row for row in data.get_table("lung_guideline_drug_results")
            if row["key"] == "NRG1"
        )
        assert observed["gene"] == "NRG1"
        assert expected in observed["result"]
        assert observed["drugs"] == fields["NRG1"]["drugs"]


def test_review_selectors_cannot_match_a_prefix_or_conflicting_structured_input():
    from reportgen.core.template_bridge_358 import _variant_override_matches

    rule = {"gene": "SYN", "c_hgvs": "c.10del", "p_hgvs": "p.M4fs*3"}
    assert _variant_override_matches(rule, "SYN", locus="c.10del，\np.M4fs*3")
    assert not _variant_override_matches(rule, "SYN", locus="c.10delinsA,p.M4fs*31")
    assert not _variant_override_matches(
        rule, "SYN", c_hgvs="c.12del", locus="c.12del,p.M4fs*5",
    )
    # 报告组 12-24：p. 对上优先，其次 c.。前缀仍不算对上。
    assert _variant_override_matches(rule, "SYN", c_hgvs="c.12del", p_hgvs="p.M4fs*3")
    assert _variant_override_matches(rule, "SYN", c_hgvs="c.10del", p_hgvs="p.M4fs")
    assert not _variant_override_matches(rule, "SYN", c_hgvs="c.10", p_hgvs="p.M4fs*")
    assert not _variant_override_matches(rule, "SYN", c_hgvs="c.10del", hgvs_mode="p")
    assert _variant_override_matches(rule, "SYN", c_hgvs="c.10del", hgvs_mode="c")


def test_exact_literature_review_does_not_populate_treatment_columns():
    from reportgen.panels.loader import load_panel_package
    from reportgen.rules.lung_final import _add_summary_rows, _attach_review_sources
    from reportgen.rules.schema import load_rule_yaml

    package = load_panel_package(PANEL, project_root=ROOT)
    catalog = load_rule_yaml(package.resolve_rule_file("drugs"))["review_only_associations"]
    # EGFR L861Q、HRAS A146V 已按报告组终稿转为精确位点规则，待核对清单为空；
    # 下面用合成的其他癌种条目继续锁住“只标注、不给药”。
    assert catalog == []
    contract = load_rule_yaml(
        package.resolve_rule_file("clinical_context"))["clinical_context_contract"]
    synthetic = {
        "gene": "SYN", "review_id": "synthetic_other_cancer", "evidence_scope": "other_cancer",
        "reviewed_on": "2026-12-16", "transcript": "NM_000000.1", "c_hgvs": "c.100A>T",
        "p_hgvs": "p.K34*", "variant_level": ["Ⅱ类"], "source": "synthetic",
        "candidate": "合成药", "citation": "PMID 1", "url": "https://example.invalid/1",
        "reason": "synthetic", "runtime_eligible": False,
    }
    for item in [synthetic]:
        site = f"{item['c_hgvs']},\n{item['p_hgvs']}"
        cases = [(item["transcript"], True), ("", False), ("NM_000000.0", False)]
        for transcript, expected in cases:
            data = ReportData()
            row = {
                "gene": item["gene"], "transcript": transcript,
                "gene_class": "Ⅱ类", "locus": site,
            }
            data.set_table("variants_2_1", [row])
            _add_summary_rows(data, base_path=str(ROOT), brand_display={})
            _attach_review_sources(data, {"review_only_associations": [item]}, contract)
            gap = data.get_table("targeted_evidence_gaps")[0]
            sources = gap.get("review_sources") or []
            assert bool(sources) == expected
            if expected:
                assert sources[0]["citation"] == item["citation"]
                assert sources[0]["review"]["status"] == "other_cancer"
            assert not data.get_table("targeted_drug_tips")
            assert data.get_table("targeted_summary_rows")[0]["benefit_drugs"] == "--"
            assert "review_sources" not in data.get_table("targeted_summary_rows")[0]
            assert not data.get_field("targeted_drug_brand_summary")


@pytest.mark.parametrize(("change", "expected"), [
    ({}, []),
    ({"lung_histology": "小细胞肺癌"}, ["不在资料适用范围"]),
    ({"disease_extent": "未明确"}, ["未确认"]),
    ({"prior_systemic_therapy": ""}, ["未填写"]),
    ({"companion_diagnostic_status": "任意值"}, ["值无效"]),
    ({"ihc_record": {"source": "ihc_workbook", "diagnosis": "甲"}}, ["来源待复核"]),
])
def test_literature_prerequisites_never_authorize_use(change, expected):
    from reportgen.panels.loader import load_panel_package
    from reportgen.rules.lung_final import (
        _add_summary_rows,
        _attach_review_sources,
        _check_diagnosis,
    )
    from reportgen.rules.schema import load_rule_yaml

    package = load_panel_package(PANEL, project_root=ROOT)
    contract = load_rule_yaml(
        package.resolve_rule_file("clinical_context"))["clinical_context_contract"]
    # 合成的说明书类待核对条目，只用于覆盖 label_with_context 分支。
    item = {
        "gene": "SYN", "review_id": "synthetic_label_with_context",
        "evidence_scope": "label_with_context", "reviewed_on": "2026-12-16",
        "required_context_fields": [
            "lung_histology", "disease_extent", "prior_systemic_therapy",
            "companion_diagnostic_status",
        ],
        "context_requirements": {
            "lung_histology": ["非小细胞肺癌"], "disease_extent": ["转移性"],
            "prior_systemic_therapy": ["未接受"], "companion_diagnostic_status": ["已确认符合"],
        },
        "transcript": "NM_000000.1", "c_hgvs": "c.100A>T", "p_hgvs": "p.K34*",
        "variant_level": ["Ⅰ类", "Ⅱ类"], "source": "synthetic", "candidate": "合成药",
        "citation": "synthetic", "url": "https://example.invalid/label",
        "reason": "synthetic", "runtime_eligible": False,
    }
    rules = {"review_only_associations": [item]}

    def run(data):
        _add_summary_rows(data, base_path=str(ROOT), brand_display={})
        _check_diagnosis(data)
        _attach_review_sources(data, rules, contract)

    data = ReportData()
    data.context.update({key: val[0] for key, val in item["context_requirements"].items()})
    data.context.update(change)
    row = {key: item[key] for key in ("gene", "transcript", "c_hgvs", "p_hgvs")}
    row["gene_class"] = "Ⅰ类"
    data.set_table("variants_2_1", [row])
    run(data)
    review = data.get_table("targeted_evidence_gaps")[0]["review_sources"][0]["review"]
    assert [x["state"] for x in review["checks"]] == expected
    assert review["status"] == ("context_pending" if expected else "secondary_review_required")
    assert not data.get_table("targeted_drug_tips")
    assert data.get_table("targeted_summary_rows")[0]["benefit_drugs"] == "--"
    row["locus"] = f"{item['c_hgvs']},{item['p_hgvs']}"
    row["c_hgvs"] = "c.999del"
    run(data)
    assert "review_sources" not in data.get_table("targeted_evidence_gaps")[0]


def test_long_drug_lists_stay_visible_in_both_tables_for_brand_reconciliation():
    from reportgen.core.template_bridge_358 import _compact_drug_display_tables, load_panel_config
    from reportgen.panels.loader import load_panel_package

    config = load_panel_config(
        base_path=str(ROOT), panel_package=load_panel_package(PANEL, project_root=ROOT),
        template_id=TEMPLATE.stem,
    )
    columns = {
        "benefit_drugs": "\n".join(f"获益药{i}（C）" for i in range(7)),
        "caution_drugs": "\n".join(f"慎用药{i}（D）" for i in range(8)),
    }
    data = ReportData()
    tables = ("targeted_drug_tips", "variants_2_1")
    for table in tables:
        data.set_table(table, [dict(columns)])
    _compact_drug_display_tables(data, max_items=config.drug_display_max_items)
    for table in tables:
        row = data.get_table(table)[0]
        for column, expected in columns.items():
            assert row[column] == expected


def test_lung_aliases_require_an_actual_drug_and_keep_crc_order_separate():
    from reportgen.panels.loader import load_panel_package

    package = load_panel_package(PANEL, project_root=ROOT)
    data = ReportData()
    data.set_table("targeted_drug_tips", [
        {"gene": "SYN", "variant_site": "c.1A>C", "benefit_drugs": "替吡法尼类似物（D）",
         "caution_drugs": "MirdametinibX（D）", "research_drugs": "替吡法尼（D）"},
    ])
    apply_lung_final_layout(data, base_path=str(ROOT), panel_package=package)
    assert not data.get_field("targeted_drug_brand_summary")
    assert not data.get_field("targeted_brand_includes_alias")
    data.set_table("targeted_drug_tips", [
        {"gene": "SYN", "variant_site": "c.1A>C", "benefit_drugs": "Mirdametinib+阿培利司（C）",
         "caution_drugs": "替吡法尼（C）\n奥拉帕利（D）"},
    ])
    apply_lung_final_layout(data, base_path=str(ROOT), panel_package=package)
    assert data.get_field("targeted_drug_brand_summary") == (
        "替吡法尼[ZARNESTRA]、Mirdametinib[GOMEKLI]、奥拉帕利[利普卓]、阿培利司[PIQRAY]。"
    )
    doc = Document()
    doc.add_paragraph("2.上表涉及的已上市的药物名称及对应的商品名称：")
    renderer = TemplateRenderer(log_level="ERROR")
    for _ in range(2):
        renderer._apply_targeted_drug_brand_summary_to_doc(doc, data.context, require_marker=True)
        assert "商品名或别名" in doc.paragraphs[0].text
        assert "已上市" not in doc.paragraphs[0].text


@pytest.mark.parametrize(("panel", "transcript", "c_hgvs", "p_hgvs", "level", "drugs"), [
    (PANEL, "NM_001042492.3", "c.6226del", "p.D2076Mfs*6", "Ⅱ类", 7),
    (PANEL, "NM_001042492.3", "c.6226delG", "p.D2076Mfs*6", "Ⅱ类", 7),
    (PANEL, "NM_000267.3", "c.6226del", "p.D2076Mfs*6", "Ⅱ类", 7),
    (PANEL, "NM_001042492.3", "c.6855C>A", "p.Y2285*", "Ⅱ类", 7),
    (PANEL, "NM_001042492.3", "c.1A>G", "p.M1V", "Ⅰ类", 7),
    (PANEL, "NM_001042492.3", "c.6855C>A", "p.Y2285*", "Ⅲ类", 0),
    ("lung_329_pdl1", "NM_001042492.3", "c.6226del", "p.D2076Mfs*6", "Ⅱ类", 7),
    ("lung_329_pdl1", "NM_001042492.3", "c.6855C>A", "p.Y2285*", "Ⅱ类", 7),
])
def test_nf1_drugs_follow_the_exact_locus_then_the_gene(
    panel, transcript, c_hgvs, p_hgvs, level, drugs,
):
    """NF1 是失活类基因：精确位点按终稿药物列；其他位点按基因级条目（历史终稿两个 NF1 位点药物列相同），Ⅲ类不出。"""
    from reportgen.core.field_mapper import FieldMapper
    from reportgen.panels.loader import load_panel_package
    from reportgen.rules.targeted_drugs import load_targeted_drug_rule_context

    context = load_targeted_drug_rule_context(
        load_panel_package(panel, project_root=ROOT),
        clinical_context={"lung_histology": "非小细胞肺癌", "disease_extent": "转移性",
                          "companion_diagnostic_status": "已确认符合"},
    )
    assert "NF1" in context["gene_level_review_pending"]["allowed_genes"]
    mapper = FieldMapper(config_dir=str(ROOT / "config"), log_level="ERROR")
    benefit, caution, _ = mapper._lookup_targeted_drugs_for_variant(
        "NF1", c_point=c_hgvs, p_point=p_hgvs, variant_level=level,
        transcript=transcript, cancer_type="肺癌", targeted_drug_rules=context,
    )
    items = [x for x in benefit.splitlines() if x.strip() and x != "--"]
    assert len(items) == drugs
    if drugs:
        assert items[2] == "曲美替尼（C）" and caution == "--"


@pytest.mark.parametrize(("variations", "expected"), [
    ([("c.1799T>A", "p.V600E")], "c.1799T>A，p.V600E"),
    ([("c.1798G>A", "p.V600M")], "未见V600E变异"),
    ([("c.1781A>G", "p.D594G")], "未见V600E变异"),
    ([], "未见变异"),
])
def test_braf_row_never_claims_whole_gene_negative_when_other_braf_found(
    tmp_path, variations, expected,
):
    from reportgen.core.template_bridge_358 import (
        _build_nccn_and_immune_fields,
        load_panel_config,
    )
    from reportgen.models.excel_data import ExcelDataSource
    from reportgen.panels.loader import load_panel_package

    config = load_panel_config(
        base_path=str(ROOT), panel_package=load_panel_package(PANEL, project_root=ROOT),
        template_id=TEMPLATE.stem,
    )
    path = tmp_path / "synthetic.xlsx"
    path.write_bytes(b"synthetic")
    excel = ExcelDataSource(file_path=str(path), table_data={}, sheet_names=[])
    variants = [
        {"gene": "BRAF", "cHGVS": c, "pHGVS": p, "gene_class": "Ⅱ类"}
        for c, p in variations
    ]
    data = ReportData()
    _build_nccn_and_immune_fields(data, variants, excel, panel_config=config)
    row = next(r for r in data.get_table("lung_guideline_drug_results") if r["key"] == "BRAF")
    assert row["result"] == expected


@pytest.mark.parametrize(("panel", "transcript", "c_hgvs", "p_hgvs", "level", "drugs"), [
    (PANEL, "NM_005228.5", "c.2582T>A", "p.L861Q", "Ⅰ类", 45),
    (PANEL, "NM_005228.5", "c.2582T>A", "p.L861Q", "Ⅱ类", 45),
    (PANEL, "NM_005228.4", "c.2582T>A", "p.L861Q", "Ⅰ类", 0),
    (PANEL, "NM_005228.5", "c.2303G>T", "p.S768I", "Ⅰ类", 0),
    (PANEL, "NM_005228.5", "c.2582T>A", "p.L861Q", "Ⅲ类", 0),
    # p. 对上即可（c. 写法不同），没有 p. 时看 c.
    (PANEL, "NM_005228.5", "c.2581_2582delinsCA", "p.L861Q", "Ⅰ类", 45),
    (PANEL, "NM_005228.5", "c.2582T>A", "", "Ⅰ类", 45),
    ("lung_329_pdl1", "NM_005228.5", "c.2582T>A", "p.L861Q", "Ⅰ类", 0),
])
def test_egfr_l861q_report_group_drugs_stay_on_the_exact_588_locus(
    panel, transcript, c_hgvs, p_hgvs, level, drugs,
):
    """修改版终稿只给了 L861Q 这一个 EGFR 位点的药物列。"""
    from reportgen.core.field_mapper import FieldMapper
    from reportgen.panels.loader import load_panel_package
    from reportgen.rules.targeted_drugs import load_targeted_drug_rule_context

    context = load_targeted_drug_rule_context(
        load_panel_package(panel, project_root=ROOT),
        clinical_context={"lung_histology": "非小细胞肺癌", "disease_extent": "转移性",
                          "companion_diagnostic_status": "已确认符合"},
    )
    mapper = FieldMapper(config_dir=str(ROOT / "config"), log_level="ERROR")
    benefit, caution, _ = mapper._lookup_targeted_drugs_for_variant(
        "EGFR", c_point=c_hgvs, p_point=p_hgvs, variant_level=level,
        transcript=transcript, cancer_type="肺癌", targeted_drug_rules=context,
    )
    items = [x for x in benefit.splitlines() if x.strip() and x != "--"]
    assert len(items) == drugs
    if drugs:
        assert items[0] == "阿法替尼（A）" and items[-1] == "伦康依隆妥单抗+甲磺酸阿美替尼（C）"
        assert sum(x.endswith("（A）") for x in items) == 12
        assert "甲磺酸氘申艾替尼（C）" in items and caution == "--"


_REVISED_BRANDS = (
    "阿法替尼[吉泰瑞]、奥希替尼[泰瑞沙]、厄洛替尼[特罗凯]、达可替尼[多泽润]、吉非替尼[易瑞沙]、"
    "盐酸埃克替尼[凯美纳]、甲磺酸阿美替尼[阿美乐]、甲磺酸伏美替尼[艾弗沙]、甲磺酸贝福替尼[赛美纳]、"
    "芦康沙妥珠单抗[佳泰莱]、德达博妥单抗[达卓优]、马来酸美凡厄替尼[迈瑞东]、埃万妥单抗[锐珂]、"
    "兰泽替尼[LECLAZA]、盐酸佐利替尼[泽瑞尼]、甲磺酸氘申艾替尼[卡达沙]、伦康依隆妥单抗[宜泽康]、"
    "舒沃替尼[舒沃哲]、苹果酸法米替尼[艾比特]、依维莫司[飞尼妥]、替西罗莫司[TORISEL]、"
    "曲美替尼[迈吉宁]、贝美替尼[MEKTOVI]、奥拉帕利[利普卓]、贝伐珠单抗[安维汀]、"
    "雷莫西尤单抗[希冉择]、西妥昔单抗[爱必妥]、阿贝西利[唯择]。"
)


def test_revised_final_brand_note_order_and_a_level_first():
    from reportgen.panels.loader import load_panel_package
    from reportgen.rules.schema import load_rule_yaml

    package = load_panel_package(PANEL, project_root=ROOT)
    rules = load_rule_yaml(package.resolve_rule_file("drugs"))
    egfr = next(r for r in rules["targeted_drug_rules"]["reviewed_variant_overrides"]
                if r["gene"] == "EGFR")
    nf1 = next(r for r in rules["targeted_drug_rules"]["reviewed_variant_overrides"]
               if r["gene"] == "NF1")
    tp53 = "\n".join([
        "AZD1775（C）", "AZD1775+奥拉帕利（C）", "Alisertib（C）",
        "Alisertib+AZD1775（C）", "Eprenetapopt（C）",
    ])
    data = ReportData()
    data.set_table("targeted_drug_tips", [
        {"gene": "TP53", "variant_site": "c.97_103del,\np.S33Cfs*9", "benefit_drugs": tp53,
         "caution_drugs": "--"},
        {"gene": "EGFR", "variant_site": "c.2582T>A,\np.L861Q",
         "benefit_drugs": "\n".join(egfr["benefit_drugs"]), "caution_drugs": "--"},
        {"gene": "NF1", "variant_site": "c.6226del,\np.D2076Mfs*6",
         "benefit_drugs": "\n".join(nf1["benefit_drugs"]), "caution_drugs": "--"},
    ])
    data.set_table("gene_knowledge_sections", [{"gene": "TP53"}, {"gene": "EGFR"}, {"gene": "NF1"}])
    apply_lung_final_layout(data, base_path=str(ROOT), panel_package=package)
    assert data.get_field("targeted_drug_brand_summary") == _REVISED_BRANDS
    assert not data.get_field("targeted_brand_includes_alias")
    # 报告组 12-09：有 A 级药物的变异排最上面；第三部分同序。
    assert [r["gene"] for r in data.get_table("targeted_summary_rows")] == ["EGFR", "TP53", "NF1"]
    assert [r["gene"] for r in data.get_table("gene_knowledge_sections")] == ["EGFR", "TP53", "NF1"]
    # 12-02 终版的相对顺序不受合并影响。
    data = ReportData()
    data.set_table("targeted_drug_tips", [{
        "gene": "SYN", "variant_site": "c.1A>C",
        "benefit_drugs": "\n".join([
            "阿培利司（C）", "奥拉帕利（C）", "索拉非尼（C）",
            "司美替尼（C）", "贝美替尼（C）", "曲美替尼（C）",
        ]),
        "caution_drugs": "--",
    }])
    apply_lung_final_layout(data, base_path=str(ROOT), panel_package=package)
    assert data.get_field("targeted_drug_brand_summary").split("、")[0].startswith("曲美替尼")
    assert [x.split("[")[0] for x in data.get_field("targeted_drug_brand_summary").split("、")] == [
        "曲美替尼", "贝美替尼", "司美替尼", "索拉非尼", "奥拉帕利", "阿培利司",
    ]


@pytest.mark.parametrize("display", [
    {"brands": {"阿法替尼": "改名"}, "brands_source": "x"},
    {"brands": {"新药": ""}, "brands_source": "x"},
    {"brands": {"新药": "新名"}},
])
def test_panel_brands_only_add_sourced_names_missing_from_shared_table(display):
    from reportgen.core.template_bridge_358 import _build_targeted_drug_brand_summary_result

    with pytest.raises(ValueError):
        _build_targeted_drug_brand_summary_result(
            [{"benefit_drugs": "阿法替尼（A）", "caution_drugs": "--"}],
            base_path=str(ROOT), brand_display=display,
        )


def test_guideline_and_nccn_labels_follow_report_group_originals(tmp_path):
    from reportgen.core.template_bridge_358 import (
        _build_nccn_and_immune_fields,
        load_panel_config,
    )
    from reportgen.models.excel_data import ExcelDataSource
    from reportgen.panels.loader import load_panel_package

    path = tmp_path / "synthetic.xlsx"
    path.write_bytes(b"synthetic")
    excel = ExcelDataSource(file_path=str(path), table_data={}, sheet_names=[])
    variants = [{"gene": "EGFR", "cHGVS": "c.2582T>A", "pHGVS": "p.L861Q",
                 "exon": "21", "gene_class": "Ⅰ类"}]
    results = {}
    for panel, template in ((PANEL, TEMPLATE.stem), (PANEL, ""), ("lung_329_pdl1", TEMPLATE.stem)):
        config = load_panel_config(
            base_path=str(ROOT), panel_package=load_panel_package(panel, project_root=ROOT),
            template_id=template,
        )
        data = ReportData()
        _build_nccn_and_immune_fields(data, variants, excel, panel_config=config)
        row = next(r for r in data.get_table("lung_guideline_drug_results") if r["key"] == "EGFR")
        results[(panel, template)] = row["result"]
        if panel == PANEL:
            labels = [r["gene"] for r in data.get_table("nccn_results") if r["gene"]]
            for label in ("ERBB2\n（HER2）", "FGFR1/2/3", "NTRK1/2/3", "BRCA1/2", "IDH1/2"):
                assert label in labels
    # 只有终版模板改用全角逗号；其他模板和 329 保持原样。
    assert results[(PANEL, TEMPLATE.stem)] == "c.2582T>A，p.L861Q"
    assert results[(PANEL, "")] == "c.2582T>A,p.L861Q"
    assert results[("lung_329_pdl1", TEMPLATE.stem)] == "c.2582T>A,p.L861Q"


def _ct1000_rows(drug, *rows):
    keys = ("annotation", "rs", "gene", "level", "genotype", "result")
    return [{"drug": drug, **dict(zip(keys, row))} for row in rows]


def test_final_chemo_tables_follow_ct1000_rows_labels_and_marker_analysis():
    rules = load_rule_yaml(ROOT / "panels" / PANEL / "rules" / "chemotherapy_detail.yaml")
    assert len(rules["tables"]) == 32 and len(rules["row_labels"]) == 104
    cis = "顺铂（cisplatin）"
    summaries = [
        {"source_drug": cis, "efficacy_code": "H", "toxicity_code": "H", "rows": _ct1000_rows(
            cis,
            ("cisplatin,Neoplasms,Osteosarcoma,Testicular Neoplasms and Urinary Bladder Neoplasms",
             "rs2228001", "XPC", "1B", "GT", "相比TT基因型，毒副作用风险可能较高"),
            ("cisplatin,oxaliplatin and Neoplasms", "", "GSTM1", "2B", "non-null/null", "示例"),
        )},
        {"source_drug": "他莫昔芬（tamoxifen）", "efficacy_code": "L", "toxicity_code": "H",
         "rows": _ct1000_rows("他莫昔芬（tamoxifen）", ("新注释", "rs1", "CYP2D6", "", "AA", ""))},
        {"source_drug": "他莫昔芬（tamoxifen）", "efficacy_code": "H", "toxicity_code": "H",
         "rows": _ct1000_rows("他莫昔芬（tamoxifen）", ("新注释", "rs1", "CYP2D6", "", "AA", ""))},
    ]
    data = ReportData()
    data.set_table("drug_kabo", [{"DrugDisplay": "卡铂", "Gene": "旧CtDrug行"}])
    data.set_table("irinotecan_safety_rows", [{"drug": "伊立替康剂量安全性"}])
    apply_ct1000_detail(data, summaries, rules)

    shunbo = data.get_table("drug_shunbo")
    assert [(r["DrugDisplay"], r["DrugMerge"], r["Locus"]) for r in shunbo] == [
        ("cisplatin\n顺铂", "restart", "rs2228001"), ("", "continue", "-"),
    ]
    assert data.get_field("drug_shunbo_analysis").endswith(
        "根据基因检测结果， 提示您在接受顺铂化合物治疗时，"
        "药物敏感性可能较高，毒副作用风险可能较高。"
    )
    # 重复药块只出一次；未登记注释回退为“英文名+中文名”；空位显示“-”；两个标记都列出。
    tam = data.get_table("drug_tamoxifen")
    assert [(r["DrugDisplay"], r["Level"], r["Result"]) for r in tam] == [
        ("tamoxifen\n他莫昔芬", "-", "-"),
    ]
    assert data.get_field("drug_tamoxifen_analysis").endswith(
        "药物敏感性可能较低/较高，毒副作用风险可能较高。"
    )
    # 没有 Ct1000 的药保留原表、不出结果解析；新增的两张表为空循环。
    assert data.get_table("drug_kabo")[0]["Gene"] == "旧CtDrug行"
    assert data.get_field("drug_kabo_analysis") == ""
    assert data.get_table("drug_temozolomide") == []
    assert data.get_table("irinotecan_safety_rows")[0]["drug"] == "伊立替康"


def test_pdl1_summary_keeps_colon_before_comparators():
    data = ReportData()
    data.set_field("pdl1_result", "阴性")
    data.set_field("pdl1_tps_display", "<1%")
    data.set_field("pdl1_cps_display", "1")
    apply_final_report_display_fields(data)
    assert data.get_field("pdl1_summary_display") == "阴性\n（TPS：＜1%；CPS：1）"


def _group_part3_rules():
    locus = {"gene": "EGFR", "transcript": "NM_005228.5", "c_hgvs": "c.1A>T", "p_hgvs": "p.M1L"}
    return {
        "gene_intros": {"EGFR": "示例简介。"},
        "gene_lung_paragraphs": {"TP53": {
            "paragraph": "肺癌段落。因此，该样本检出的突变可能与疾病的发生发展相关。",
            "conclusion": "因此，该样本检出的突变可能与疾病的发生发展相关。"}},
        "variant_analyses": [{**locus, "paragraphs": ["结构域段。", "含结直肠癌适应症的原文段。"]}],
        "drug_blocks": [{"variants": [locus], "header": "EGFR：c.1A>T，p.M1L突变相应靶向药物",
                         "items": [{"drug_name": "甲药（Drug A）、乙药（Drug B）",
                                    "relation": ["关联段。"],
                                    "clinical": ["临床段一。", "临床段二。"]}]}],
        "references": ["PMID:123 Example title."],
    }


def _group_part3_data(*, part2_drugs="甲药（A）\n乙药（C）\n丙药（C）", transcript="NM_005228.5",
                      placeholder=False):
    data = ReportData()
    data.set_table("variants", [{"gene": "EGFR", "transcript": transcript, "cHGVS": "c.1A>T",
                                 "pHGVS": "p.M1L", "benefit_drugs": part2_drugs}])
    legacy = "旧结构域段。\n结直肠癌旧段落。因此，该样本检出的突变可能与疾病的发生发展相关。"
    data.set_table("gene_knowledge_sections", [
        {"gene": "EGFR", "transcript": transcript, "c_hgvs": "c.1A>T", "p_hgvs": "p.M1L",
         "intro": "占位简介。", "mutation_analysis": "占位解析。",
         "mutation_narrative": "占位解析。",
         "fixed_domain_text": "占位结构域。"},
        {"gene": "EGFR", "transcript": "NM_005228.5", "c_hgvs": "c.2A>T", "p_hgvs": "p.M1V",
         "intro": "占位简介。", "mutation_analysis": "其他位点解析。",
         "mutation_narrative": "其他位点解析。"},
        {"gene": "TP53", "c_hgvs": "c.3G>A", "p_hgvs": "p.M1I",
         "_legacy_cancer_source": {"source_id": "s1"},
         "mutation_analysis": legacy, "mutation_narrative": legacy},
        {"gene": "TP53", "c_hgvs": "c.4G>A", "p_hgvs": "p.V2I",
         "_legacy_cancer_source": {"source_id": "s1"},
         "mutation_analysis": "结直肠癌旧段落。因此，该突变为致病突变。",
         "mutation_narrative": "结直肠癌旧段落。因此，该突变为致病突变。"},
    ])
    data.set_table("drug_analysis_sections", [{
        "gene": "EGFR", "c_hgvs": "c.1A>T", "p_hgvs": "p.M1L", "drug_type": "benefit",
        "drug_name": "甲药（A）\n【待报告组审】", "relation": "占位。", "clinical": "占位。",
    }] if placeholder else [])
    data.set_field("reference_lookup", {"pmid": {}, "trial": {}, "other": []})
    return data


def test_report_group_part3_applies_only_to_exact_loci_and_reviewed_reuse():
    data = _group_part3_data()
    applied = apply_report_group_part3(data, _group_part3_rules())
    exact, other, tp53, tp53_other = data.get_table("gene_knowledge_sections")
    assert exact["intro"] == other["intro"] == "示例简介。"
    assert exact["mutation_analysis"] == "结构域段。\n含结直肠癌适应症的原文段。"
    assert exact["fixed_domain_text"] == ""
    assert other["mutation_analysis"] == "其他位点解析。"
    # TP53 肺癌段落只替换结论句相同的历史段落，结论不同的不动。
    assert tp53["mutation_narrative"].endswith(
        "肺癌段落。因此，该样本检出的突变可能与疾病的发生发展相关。"
    )
    assert "_legacy_cancer_source" not in tp53 and "_legacy_cancer_source" in tp53_other
    assert tp53_other["mutation_analysis"].startswith("结直肠癌旧段落")
    # 第二部分已列该位点药物时，才补出报告组用药块；文字按段落原样展开。
    (block,) = data.get_table("drug_benefit_sections")
    assert block["header"] == "EGFR：c.1A>T，p.M1L突变相应靶向药物"
    assert block["clinical"] == "临床段一。\n临床段二。"
    assert data.get_field("reference_lookup")["pmid"]["123"] == "PMID:123 Example title."
    assert applied["inserted_blocks"] == 1 and applied["analyses"] == 1

    # 桥接层的“待报告组审”占位块由报告组原文取代。
    data = _group_part3_data(placeholder=True)
    apply_report_group_part3(data, _group_part3_rules())
    (block,) = data.get_table("drug_analysis_sections")
    assert block["relation"] == "关联段。" and "【待报告组审】" not in block["drug_name"]

    # 转录本不同、或用药块列了第二部分没有的药，都不生效。
    for kwargs in ({"transcript": "NM_000000.1"}, {"part2_drugs": "甲药（A）"}):
        data = _group_part3_data(**kwargs)
        apply_report_group_part3(data, _group_part3_rules())
        assert data.get_table("drug_benefit_sections") == []
        if "transcript" in kwargs:
            assert data.get_table("gene_knowledge_sections")[0]["mutation_analysis"] == "占位解析。"


def test_cross_cancer_policy_exempts_only_report_group_paragraphs():
    data = _group_part3_data()
    apply_report_group_part3(data, _group_part3_rules())
    sections = data.get_table("gene_knowledge_sections")
    sections[1]["mutation_analysis"] = "未经报告组审核的结直肠癌段落。"
    data.set_table("gene_knowledge_sections", sections)
    policy = {"enabled": True, "cross_cancer_residual_scan": {
        "enabled": True, "runtime_action": "suppress_unsafe_fields",
        "suppressed_text": "隔离提示。", "terms": ["结直肠癌"]}}
    result = apply_part3_cross_cancer_policy(data, policy)
    exact, other, _, tp53_other = data.get_table("gene_knowledge_sections")
    assert "含结直肠癌适应症的原文段。" in exact["mutation_analysis"]
    assert other["mutation_analysis"] == "隔离提示。"
    assert "隔离提示。" in tp53_other["mutation_analysis"]
    assert {(h["row_index"], h["field"]) for h in result["rows"]} >= {(1, "mutation_analysis")}
    assert not any(h["row_index"] == 0 for h in result["rows"])


def test_report_group_part3_rule_is_verbatim_scoped_and_cited():
    import re

    rules = load_rule_yaml(ROOT / "panels" / PANEL / "rules" / "report_group_part3.yaml")
    from reportgen.rules.lung_final import report_group_paragraphs

    text = "\n".join(report_group_paragraphs(rules))
    assert rules["templates"] == ["lung_588_pdl1_final_v2"]
    assert not re.search(r"LZ\d{6}", text)
    assert all(v["transcript"].startswith("NM_") for v in rules["variant_analyses"])
    cited = {x for b in re.findall(r"\[([^\]]+)\]", text)
             for x in re.split(r"[，,、;；\s]+", b) if re.fullmatch(r"\d{6,9}", x)}
    listed = {re.match(r"PMID:(\d+)", ref).group(1) for ref in rules["references"]}
    assert cited <= listed


def test_final_layout_shows_frequency_as_excel_value():
    from reportgen.rules.lung_final import _excel_frequency_display

    data = ReportData()
    data.set_table("variants_2_1", [{"af_pct": "0.70"}, {"af_pct": "23.13"}, {"af_pct": "10"}])
    data.set_table("gene_knowledge_sections", [{
        "header": "HRAS：c.437C>T，p.A146V；0.70%",
        "mutation_desc": "……此突变在样本中的突变丰度为0.70%。",
    }])
    _excel_frequency_display(data)
    assert [r["af_pct"] for r in data.get_table("variants_2_1")] == ["0.7", "23.13", "10"]
    (row,) = data.get_table("gene_knowledge_sections")
    assert row["header"].endswith("；0.7%") and row["mutation_desc"].endswith("丰度为0.7%。")


def test_final_reference_list_follows_first_citation_with_uniform_pmid_prefix(tmp_path):
    from docx import Document
    from reportgen.core.template_renderer import TemplateRenderer

    path = tmp_path / "refs.docx"
    doc = Document()
    doc.add_paragraph("先引[24579064，CTR20201234]，再引[20664172，NCT04305496]。")
    doc.add_paragraph("5. 参考文献")
    doc.add_paragraph("PMID:0000001 stale")
    doc.save(path)
    ctx = {
        "reference_lookup": {
            "pmid": {"24579064": "PMID:24579064 BRCA paper", "20664172": "PMID: 20664172 PI3K"},
            "trial": {},
            "other": [],
        },
        "reference_section_display": {"order": "appearance", "pmid_prefix": "PMID: "},
    }
    TemplateRenderer(log_level="ERROR")._rebuild_reference_section(str(path), ctx)
    texts = [(p.text or "").strip() for p in Document(path).paragraphs]
    refs = [t for t in texts[texts.index("5. 参考文献") + 1:] if t]
    assert refs == [
        "PMID: 24579064 BRCA paper",
        "PMID: 20664172 PI3K",
        "CTR20201234 https://chinadrugtrials.org.cn.",
        "NCT04305496 https://clinicaltrials.gov.",
    ]


def test_final_layout_restores_template_bold_and_underline():
    """Generic cleanup must not change the report group's own emphasis (12-09 #10/#12)."""

    def styled(doc, *pieces):
        paragraph = doc.add_paragraph()
        for text, bold, underline in pieces:
            run = paragraph.add_run(text)
            run.bold, run.underline = bold, underline
        return paragraph

    template = Document()
    styled(template, ("综合分析结果：", True, True), ("{{ pdl1_comprehensive_analysis }}", True, False))
    styled(template, ("[福可维]", False, False))
    styled(template, ("对委托人", False, False), ("     组织     ", False, True), ("的PD-L1", False, False))
    styled(template, ("EGFR", False, True))

    report = Document()
    styled(report, ("综合分析结果：PD-L1阴性", True, False))
    styled(report, ("[福可维]", True, False))
    styled(report, ("对委托人     组织     的PD-L1", False, False))
    styled(report, ("EGFR", False, False))  # generated twice: links, left alone
    styled(report, ("EGFR", False, False))

    assert _restore_template_emphasis(report, template) == 3
    flags = [[(r.text, bool(r.bold), bool(r.underline)) for r in p.runs] for p in report.paragraphs]
    assert flags[0] == [("综合分析结果：", True, True), ("PD-L1阴性", True, False)]
    assert flags[1] == [("[福可维]", False, False)]
    assert flags[2] == [("对委托人", False, False), ("     组织     ", False, True), ("的PD-L1", False, False)]
    assert flags[3] == flags[4] == [("EGFR", False, False)]


@pytest.mark.parametrize(("panel", "gene", "first", "count"), [
    (PANEL, "TP53", "AZD1775（C）", 5),
    (PANEL, "ATM", "奥拉帕利（C）", 13),
    (PANEL, "BRCA2", "奥拉帕利（C）", 14),
    (PANEL, "MLH1", "他拉唑帕利+阿替利珠单抗（C）", 3),
    (PANEL, "PMS2", "奥拉帕利（C）", 1),
    (PANEL, "BRAF", "康奈非尼+贝美替尼（C）", 10),
    ("lung_329_pdl1", "TP53", "AZD1775（C）", 5),
])
def test_gene_level_drugs_cover_class_one_and_two_but_not_three(panel, gene, first, count):
    """内部库基因级条目只标Ⅱ类，Ⅰ类变异曾因此不带药。"""
    from reportgen.core.field_mapper import FieldMapper
    from reportgen.panels.loader import load_panel_package
    from reportgen.rules.targeted_drugs import load_targeted_drug_rule_context

    context = load_targeted_drug_rule_context(load_panel_package(panel, project_root=ROOT))
    mapper = FieldMapper(config_dir=str(ROOT / "config"), log_level="ERROR")
    found = {}
    for level in ("Ⅰ类", "Ⅱ类", "Ⅲ类"):
        benefit, _, _ = mapper._lookup_targeted_drugs_for_variant(
            gene, c_point="c.1A>G", p_point="p.M1V", variant_level=level,
            transcript="", cancer_type="肺癌", targeted_drug_rules=context,
        )
        found[level] = [x for x in benefit.splitlines() if x.strip() and x != "--"]
    assert found["Ⅰ类"] == found["Ⅱ类"]
    assert len(found["Ⅱ类"]) == count and found["Ⅱ类"][0] == first
    assert found["Ⅲ类"] == []


_FULL_CONTEXT = {"lung_histology": "非小细胞肺癌", "disease_extent": "转移性",
                 "companion_diagnostic_status": "已确认符合"}


def _history_lookup(gene, c_hgvs, p_hgvs, level="Ⅱ类", transcript=""):
    from reportgen.core.field_mapper import FieldMapper
    from reportgen.panels.loader import load_panel_package
    from reportgen.rules.targeted_drugs import load_targeted_drug_rule_context

    context = load_targeted_drug_rule_context(
        load_panel_package(PANEL, project_root=ROOT), clinical_context=_FULL_CONTEXT,
    )
    mapper = FieldMapper(config_dir=str(ROOT / "config"), log_level="ERROR")
    benefit, caution, _ = mapper._lookup_targeted_drugs_for_variant(
        gene, c_point=c_hgvs, p_point=p_hgvs, variant_level=level,
        transcript=transcript, cancer_type="肺癌", targeted_drug_rules=context,
    )
    return [x for x in benefit.splitlines() if x.strip() and x != "--"], caution


def _history_rule(rule_id):
    rows = load_rule_yaml(ROOT / "panels" / PANEL / "rules" / "drugs.yaml")[
        "targeted_drug_rules"]["reviewed_variant_overrides"]
    return next(r for r in rows if r["rule_id"] == rule_id)


def test_history_finals_bring_each_locus_its_own_drug_list():
    """报告组 12-24 历史终稿：位点按 p.→c. 对上就出该位点终稿药物列。"""
    l858r = _history_rule("lung588_history_egfr_p_l858r")
    items, caution = _history_lookup("EGFR", "c.2573T>G", "p.L858R", "Ⅰ类", "NM_005228.5")
    assert items == l858r["benefit_drugs"] and items[0] == "吉非替尼（A）" and len(items) == 57
    # L858R 与 L861Q 各用各的终稿药物列
    l861q, _ = _history_lookup("EGFR", "c.2582T>A", "p.L861Q", "Ⅰ类", "NM_005228.5")
    assert l861q[0] == "阿法替尼（A）" and l861q != items
    # 剪接位点没有 p.，按 c. 对上
    splice = _history_rule("lung588_history_mlh1_c_677_1g_a")
    assert "p_hgvs" not in splice
    items, _ = _history_lookup("MLH1", "c.677+1G>A", "", "Ⅱ类", splice["transcript"])
    assert items == splice["benefit_drugs"]
    # 失活类基因：位点没对上按基因带；Ⅲ类不出
    assert _history_lookup("VHL", "c.1A>G", "p.M1V", "Ⅱ类")[0] == ["贝伐珠单抗（C）", "舒尼替尼（C）", "依维莫司（C）"]
    assert _history_lookup("VHL", "c.1A>G", "p.M1V", "Ⅲ类")[0] == []
    # 驱动基因：位点没对上就不带（EGFR S768I 不在历史终稿里）
    assert _history_lookup("EGFR", "c.2303G>T", "p.S768I", "Ⅰ类", "NM_005228.5")[0] == []


def test_history_finals_library_is_scoped_and_carries_no_case_identifiers():
    import re

    raw_drugs = (ROOT / "panels" / PANEL / "rules" / "drugs.yaml").read_text(encoding="utf-8")
    raw_part3 = (ROOT / "panels" / PANEL / "rules" / "report_group_part3.yaml").read_text(encoding="utf-8")
    for text in (raw_drugs, raw_part3):
        assert not re.search(r"LZ\d{6}", text)
        assert not re.search(r"丰度为\s*\d", text)
    policy = load_rule_yaml(ROOT / "panels" / PANEL / "rules" / "drugs.yaml")["targeted_drug_rules"]
    history = [r for r in policy["reviewed_variant_overrides"]
               if r["rule_id"].startswith("lung588_history_")]
    assert len(history) == 43
    for row in history:
        assert row["panels"] == ["lung_588_pdl1"]
        assert row["variant_level"] == ["Ⅰ类", "Ⅱ类"]
        assert row["transcript"].startswith("NM_") and row["c_hgvs"].startswith("c.")
        assert row["source_refs"] == [{"type": "report_group_history_final",
                                       "id": "wechat-20261224-588-history-finals"}]
        assert row["required_context_fields"] == [
            "lung_histology", "disease_extent", "companion_diagnostic_status"]
    selectors = [(r["gene"], r["transcript"], r.get("p_hgvs") or r["c_hgvs"])
                 for r in policy["reviewed_variant_overrides"]]
    assert len(selectors) == len(set(selectors))
    # 驱动基因的药跟具体位点走，不登记基因级条目（BRAF、PIK3CA 为 12-25 前内部库已有条目）
    drivers = {"EGFR", "KRAS", "NRAS", "HRAS", "ALK", "ROS1", "RET", "MET", "ERBB2",
               "IDH1", "IDH2", "NTRK1", "NTRK2", "NTRK3", "FGFR1", "FGFR2", "FGFR3", "KIT"}
    pending = policy["gene_level_review_pending"]
    assert not drivers & set(pending["allowed_genes"])
    assert not drivers & set(pending["fallback_overrides"])


def test_report_group_part3_matches_by_p_then_c():
    rules = _group_part3_rules()
    # c. 写法不同、p. 相同：仍按同一位点
    for block in (rules["variant_analyses"][0], rules["drug_blocks"][0]["variants"][0]):
        block["c_hgvs"] = "c.1_3delinsTTG"
    data = _group_part3_data()
    applied = apply_report_group_part3(data, rules)
    exact, other, *_ = data.get_table("gene_knowledge_sections")
    assert exact["mutation_analysis"] == "结构域段。\n含结直肠癌适应症的原文段。"
    assert other["mutation_analysis"] == "其他位点解析。"
    assert applied["analyses"] == 1 and applied["inserted_blocks"] == 1

    # 原文层只有 c.（剪接等）：按 c. 对上
    rules = _group_part3_rules()
    for block in (rules["variant_analyses"][0], rules["drug_blocks"][0]["variants"][0]):
        block["p_hgvs"] = ""
    data = _group_part3_data()
    assert apply_report_group_part3(data, rules)["analyses"] == 1

    # p.、c. 都不同：不生效
    rules = _group_part3_rules()
    for block in (rules["variant_analyses"][0], rules["drug_blocks"][0]["variants"][0]):
        block.update(c_hgvs="c.9A>T", p_hgvs="p.M3L")
    data = _group_part3_data()
    applied = apply_report_group_part3(data, rules)
    assert applied["analyses"] == 0 and applied["inserted_blocks"] == 0
    assert data.get_table("gene_knowledge_sections")[0]["mutation_analysis"] == "占位解析。"
