"""Exercise customer-facing Word content without using patient documents."""
from __future__ import annotations

from io import BytesIO
from zipfile import ZipFile

import pytest
from docx import Document
from lxml import etree
from reportgen.core.report_diff import ReportDiffOptions, compare_customer_reports, compare_reports
from reportgen.core.targeted_diff import compare_targeted, targeted_snapshot
from reportgen.core.template_renderer import TemplateRenderer

HEADER = ["基因", "突变位点", "潜在获益靶向药物（证据等级）", "可能耐药或慎重药物（证据等级）"]
ROWS = [
    ["SYN", "c.1A>G, p.K1R", "甲（A）", "--"],
    ["SYN", "c.2C>G, p.T2S", "甲（A）", "--"],
    ["TEST", "c.3A>C, p.K3N", "乙（C）", "丙（D）"],
]


def _document(rows=ROWS, declared=3, brand="甲[甲牌]、乙[乙牌]"):
    doc = Document()
    doc.add_paragraph(f"本次共检出体细胞变异：7个，其中与靶向药物用药相关的变异有：{declared}个。")
    table = doc.add_table(rows=0, cols=4)
    for values in [HEADER, *rows]:
        for c, value in zip(table.add_row().cells, values):
            c.text = value
    doc.add_paragraph(f"2.上表涉及的已上市的药物名称及对应的商品名称：{brand}。")
    return doc


def _snapshot(doc):
    return targeted_snapshot(doc, [p.text for p in doc.paragraphs])


def test_matching_same_case_includes_order_and_brand_pairs(tmp_path):
    path = tmp_path / "syn.docx"
    _document().save(path)
    result = compare_customer_reports(ReportDiffOptions(str(path), str(path)))
    assert result["status"] == "PASS"
    section = result["sections"]["targeted"]
    assert section["status"] == "PASS"
    assert section["reference"] == {
        "somatic": 7, "linked": 3, "declared": 3, "displayed": 3, "brands": 2,
    }


def test_customer_comparison_preserves_all_signed_v1_sections(tmp_path):
    ref, draft = tmp_path / "ref.docx", tmp_path / "draft.docx"
    _document().save(ref)
    _document([*ROWS[:2], [*ROWS[2][:2], "--", "--"]], 2).save(draft)
    opts = ReportDiffOptions(str(ref), str(draft))
    legacy = compare_reports(opts)
    current = compare_customer_reports(opts)
    assert legacy["schema_version"] == "1.0" and current["schema_version"] == "1.1"
    assert set(legacy["sections"]) == {"documents", "text", "part3", "tables", "styles", "qa"}
    assert all(current["sections"][k] == v for k, v in legacy["sections"].items())
    assert legacy["status"] == "WARN"
    assert current["status"] == "FAIL"
    assert current["issues"][:len(legacy["issues"])] == legacy["issues"]
    assert current["sections"]["targeted"]["status"] == "FAIL"


def test_count_self_consistency_cannot_approve_missing_drugs(tmp_path):
    golden = tmp_path / "golden.docx"
    draft = tmp_path / "candidate.docx"
    _document().save(golden)
    _document([*ROWS[:2], [*ROWS[2][:2], "--", "--"]], 2, "甲[甲牌]").save(draft)
    result = compare_customer_reports(ReportDiffOptions(str(golden), str(draft), str(tmp_path)))
    assert result["status"] == "FAIL"
    s = result["sections"]["targeted"]
    assert s["reference"]["linked"] == 3 and s["candidate"]["linked"] == 2
    assert {x["code"] for x in s["issues"]} == {
        "TARGETED_DECLARED_COUNT", "TARGETED_LINKED_COUNT", "TARGETED_BENEFIT_DIFF",
        "TARGETED_CAUTION_DIFF", "TARGETED_BRANDS",
    }
    assert s["samples"][0]["gene"] == "TEST"
    summary = (tmp_path / "report_diff.md").read_text()
    assert "表内药物相关位点 | 3 | 2" in summary
    assert "客户终版　甲［甲牌］、乙［乙牌］" in summary
    assert "生成稿　甲［甲牌］\n" in summary


@pytest.mark.parametrize(("mutation", "expected"), [
    (lambda rows: [rows[2], *rows[:2]], "ORDER"),
    (lambda rows: [*rows[:2], rows[0]], "MISSING_DIFF"),
    (lambda rows: [*rows[:2], [*rows[2][:2], "乙（D）", "丙（D）"]], "BENEFIT_DIFF"),
    (lambda rows: [*rows[:2], [*rows[2][:2], "丙（D）", "乙（C）"]], "CAUTION_DIFF"),
])
def test_same_counts_do_not_conceal_changed_drugs_or_sites(mutation, expected):
    result = compare_targeted(_snapshot(_document()), _snapshot(_document(mutation(ROWS))), 1)
    assert result["status"] == "FAIL"
    assert "TARGETED_" + expected in {x["code"] for x in result["issues"]}


def test_changed_order_identifies_moved_sites_in_a_short_header_variant():
    other = _document([ROWS[-1], *ROWS[:-1]])
    other.tables[0].cell(0, 3).text = "慎用药物"
    result = compare_targeted(_snapshot(_document()), _snapshot(other), 3)
    assert [i["code"] for i in result["issues"]] == ["TARGETED_ORDER"]
    assert [s["fields"] for s in result["samples"]] == [["position"]] * 3
    assert [(s["reference"]["position"], s["candidate"]["position"])
            for s in result["samples"]] == [(1, 2), (2, 3), (3, 1)]


def test_adjacent_merge_is_idempotent_and_preserves_every_other_site(tmp_path):
    path = tmp_path / "merge.docx"
    rows = [*ROWS[:2], ["SYN", "c.4A>G", "其他（B）", "--"], ["NEXT", "c.5A>G", "其他（B）", "--"]]
    doc = _document(rows, 4)
    doc.tables[0].rows[2].cells[0].text = ""
    doc.save(path)
    renderer = TemplateRenderer(log_level="ERROR")
    for _ in range(2):
        renderer._restore_reviewed_vertical_cell_merges(str(path), merge_identical_drugs=True)
        snap = _snapshot(Document(path))
        assert snap["linked"] == 4
        assert [r["merged"][2] for r in snap["rows"]] == ["restart", "continue", "", ""]
        assert [r["merged"][3] for r in snap["rows"]] == ["restart", "continue", "continue", ""]
        assert snap["rows"][1]["benefit"] == "甲(A)"
        assert snap["rows"][2]["benefit"] == "其他(B)"
    assert {"TARGETED_MERGED_DIFF"} == {
        x["code"] for x in compare_targeted(_snapshot(_document(rows, 4)), snap, 3)["issues"]
    }


def test_unreadable_and_non_targeted_tables_are_distinct():
    assert compare_targeted(None, None, 1)["status"] == "SKIP"
    old = _snapshot(_document())
    assert compare_targeted(old, None, 1)["status"] == "FAIL"
    duplicate = _document()
    duplicate.add_table(rows=1, cols=4)
    for cell, value in zip(duplicate.tables[-1].rows[0].cells, HEADER):
        cell.text = value
    assert compare_targeted(old, _snapshot(duplicate), 1)["status"] == "FAIL"
    assert compare_targeted(old, _snapshot(_document(declared=1)), 1)["status"] == "FAIL"


@pytest.mark.parametrize("kind", ["image", "styles"])
def test_broken_reference_never_passes_and_only_null_images_can_be_read(tmp_path, kind):
    ref, cand = tmp_path / "ref.docx", tmp_path / "draft.docx"
    _document().save(cand)
    with ZipFile(BytesIO(cand.read_bytes())) as source, ZipFile(ref, "w") as out:
        for name in source.namelist():
            b = source.read(name)
            if name == "word/_rels/document.xml.rels":
                root = etree.fromstring(b)
                etree.SubElement(root, root[0].tag, Id="rIdNULL", Target="../NULL",
                                 Type=root[0].get("Type").rsplit("/", 1)[0] + "/" + kind)
                b = etree.tostring(root)
            out.writestr(name, b)
    original = ref.read_bytes()
    result = compare_customer_reports(ReportDiffOptions(str(ref), str(cand)))
    assert ref.read_bytes() == original
    assert result["status"] == "FAIL"
    if kind == "image":
        assert result["sections"]["targeted"]["status"] == "PASS"
        assert result["issues"][0]["code"] == "REFERENCE_BROKEN_IMAGE"
    else:
        assert result["issues"][0]["code"] == "REFERENCE_DOCX_NOT_OPENABLE"
    reverse = compare_customer_reports(ReportDiffOptions(str(cand), str(ref)))
    assert reverse["issues"][0]["code"] == "CANDIDATE_DOCX_NOT_OPENABLE"


def test_immune_brands_are_not_used_to_fill_an_empty_targeted_note():
    doc = _document()
    doc.paragraphs[1].text = "2.上表未涉及可汇总商品名的已上市药物。"
    doc.add_paragraph("3.上表涉及的已上市的药物名称及对应的商品名称：测试[单独品牌]。")
    assert _snapshot(doc)["brands"] == []


def test_gene_merge_preserves_distinct_transcript_versions_and_drugs(tmp_path):
    doc = Document()
    path = tmp_path / "transcripts.docx"
    table = doc.add_table(rows=4, cols=9)
    table.cell(0, 0).text = "基因名称"
    table.cell(1, 1).text = "转录本号"
    table.cell(1, 2).text = "染色体"
    for index in (2, 3):
        table.cell(index, 0).text = "SYN"
        table.cell(index, 1).text = f"NM_000000.{index}"
        table.cell(index, 2).text = "1"
        table.cell(index, 7).text = f"药物{index}"
        table.cell(index, 8).text = "--"
    doc.save(path)
    renderer = TemplateRenderer(log_level="ERROR")
    renderer._restore_reviewed_vertical_cell_merges(str(path), merge_identical_drugs=True)
    result = Document(path).tables[0]
    assert [result.cell(i, 1).text for i in (2, 3)] == ["NM_000000.2", "NM_000000.3"]
    assert [result.cell(i, 7).text for i in (2, 3)] == ["药物2", "药物3"]
    assert [bool(tc.xpath("./w:tcPr/w:vMerge")) for tc in result.rows[2]._tr.tc_lst] == [
        True, False, True, False, False, False, False, False, True,
    ]
