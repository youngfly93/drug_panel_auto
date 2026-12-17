#!/usr/bin/env python3
# 步骤: 76 肺癌588报告组终版（2026-12-02）模板蒸馏
# 上游: 报告组指定的新模板终版（关系修复后副本）、.work 下私有清洗清单
# 输出: panels/lung_588_pdl1/templates/lung_588_pdl1_final_v2.docx
# 种子: 无（确定性文档变换）
"""Distil the report group's 2026-12-02 lung588 final report into a template.

The report group asked (2026-12-02) to use this final report as the new
template.  Unlike the earlier historical-golden builder, this one keeps every
fixed template paragraph and table of the final report verbatim (guideline
sections, TMB/MSI/HLA explanations, immune drug tables, chemotherapy notes,
page breaks, reading notes) and only replaces case-specific regions with
ReportGen/Jinja fields.  The patient-specific source stays outside Git.
"""

from __future__ import annotations

import copy
import argparse
import json
import sys
from pathlib import Path

from docx import Document
from docx.document import Document as DocumentObject
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

from build_lung588_template import (
    _body_paragraph,
    _collapse_between,
    _compact,
    _insert_paragraph_after,
    _normalize_zip_metadata,
    _remove_static_pdl1_image,
    _replace_cell_text,
    _replace_paragraph_text,
    _sha256,
)
from build_lung588_historical_golden_template import (
    DRUG_DETAIL_BINDINGS,
    LEGACY_FIXED_PDL1_CLASSIFICATION_TEXT,
    _load_private_scrub_manifest,
    _normalize_gene_list_table,
    _prepare_historical_toc_seed,
    _prune_unreferenced_images,
    _remove_signature_artifacts,
    _replace_basic_information,
    _replace_front_matter,
    _scan_package_tokens,
    _scrub_story_content,
    _story_parts,
    _set_paragraph_text_with_cjk_font,
    _set_table_loop_expressions,
    _stabilize_body_header_layout,
)
from build_lung588_historical_golden_template import REVIEW_DRAFT_NOTICE
from build_lung588_template import PDL1_IMAGE_NOTICE

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = (
    ROOT / "panels" / "lung_588_pdl1" / "templates" / "lung_588_pdl1_final_v2.docx"
)
TEMPLATE_VERSION = "0.6.1-review.1"
# SHA-256 of the report group's final DOCX after
# scripts/repair_docx_relationships.py removed its broken ../NULL relationship.
EXPECTED_REPAIRED_SOURCE_SHA256 = (
    "0e4000647636b94a6bcc057ab832357602c82e829cef0b647d32bbfc91c30699"
)
EXPECTED_TABLE_COUNT = 70


def _iter_innermost_paragraphs(root):
    for paragraph in root.iter(qn("w:p")):
        if paragraph.find(".//" + qn("w:p")) is None:
            yield paragraph


def _replace_inner_paragraphs_starting_with(root, prefix: str, new: str) -> int:
    """Replace whole innermost paragraphs (incl. text boxes, both mc branches)."""
    changed = 0
    for paragraph in _iter_innermost_paragraphs(root):
        nodes = list(paragraph.iter(qn("w:t")))
        joined = "".join(node.text or "" for node in nodes)
        if not nodes or not joined.strip().startswith(prefix):
            continue
        nodes[0].text = new
        for node in nodes[1:]:
            node.text = ""
        changed += 1
    return changed


def _replace_paragraph_starting_with(document: DocumentObject, prefix: str, new: str):
    matches = [p for p in document.paragraphs if (p.text or "").strip().startswith(prefix)]
    if len(matches) != 1:
        raise ValueError(f"expected one paragraph starting {prefix!r}, found {len(matches)}")
    _replace_paragraph_text(matches[0], new)
    return matches[0]


PAGE_BREAK_HEADINGS = (
    "第二部分：检测结果",
    "4.化疗药物相关检测结果",
    "4.3 临床常用化疗药物评估及解析",
    "5. 检测结果说明",
    "第三部分：基因变异及相应靶向/免疫药物解析",
    "3. 癌症相关信号通路",
)


def _anchor_page_breaks_on_headings(document: DocumentObject) -> None:
    """Move the final report's hard page breaks onto the headings themselves.

    The final report places these breaks in otherwise empty paragraphs, which
    ReportGen's blank-paragraph cleanups remove.  pageBreakBefore on the
    heading keeps the same pagination without a removable carrier paragraph.
    """
    from docx.oxml import OxmlElement

    for heading in PAGE_BREAK_HEADINGS:
        paragraph = _body_paragraph(document, heading)
        previous = paragraph._p.getprevious()
        while previous is not None and previous.tag == qn("w:p"):
            text = "".join(node.text or "" for node in previous.iter(qn("w:t")))
            breaks = previous.findall(".//" + qn("w:br"))
            page_breaks = [b for b in breaks if b.get(qn("w:type")) == "page"]
            if text.strip() or previous.find(".//" + qn("w:sectPr")) is not None:
                for br in page_breaks:
                    br.getparent().remove(br)
                break
            candidate = previous.getprevious()
            if page_breaks or not previous.findall(".//" + qn("w:drawing")):
                previous.getparent().remove(previous)
            previous = candidate
        p_pr = paragraph._p.get_or_add_pPr()
        for existing in p_pr.findall(qn("w:pageBreakBefore")):
            p_pr.remove(existing)
        marker = OxmlElement("w:pageBreakBefore")
        # CT_PPr sequence: pStyle, keepNext, keepLines, pageBreakBefore, ...
        leading = [
            child
            for child in p_pr
            if child.tag in {qn("w:pStyle"), qn("w:keepNext"), qn("w:keepLines")}
        ]
        if leading:
            leading[-1].addnext(marker)
        else:
            p_pr.insert(0, marker)


PDL1_GRADING_PREFIX = "4、定性结果判定标准"


def _guard_pdl1_grading_paragraph(document: DocumentObject) -> None:
    """Show the final's fixed TPS/CPS cutoffs only for the reviewed profile.

    Generic thresholds are assay- and indication-specific; any other PD-L1
    source record falls back to the governed classification notice.
    """
    matches = [p for p in document.paragraphs if p.text.startswith(PDL1_GRADING_PREFIX)]
    if len(matches) != 1:
        raise ValueError(f"expected one PD-L1 grading paragraph, found {len(matches)}")
    paragraph = matches[0]
    original = paragraph.text
    runs = paragraph.runs
    runs[0].text = (
        "{% if pdl1_use_reviewed_grading %}"
        + original
        + "{% else %}{{ pdl1_classification_notice }}{% endif %}"
    )
    for run in runs[1:]:
        run.text = ""


def _replace_biomarker_results(table) -> None:
    """Replace only the result column; keep the final report's fixed tips."""
    if len(table.rows) != 8 or len(table.columns) != 3:
        raise ValueError("unexpected biomarker-summary table shape")
    values = {
        "肿瘤突变负荷（TMB）": "{{ tmb_summary }}",
        "微卫星不稳定性（MSI）": "{{ msi_summary }}",
        "PD-L1表达": "{{ pdl1_summary_display }}",
        "HLA-I分型": "{{ hla_overall_zygosity }}",
        "免疫正相关基因": "{{ immune_positive_result }}",
        "免疫负相关基因": "{{ immune_negative_result }}",
        "免疫超进展相关基因": "{{ immune_hyperprogression_result }}",
    }
    seen: set[str] = set()
    for row in table.rows[1:]:
        label = _compact(row.cells[0].text)
        for expected, replacement in values.items():
            if label == _compact(expected):
                _replace_cell_text(row.cells[1], replacement)
                seen.add(expected)
                break
    missing = sorted(set(values) - seen)
    if missing:
        raise ValueError(f"biomarker summary labels changed: {missing}")


def _replace_pdl1_table(table) -> None:
    if len(table.rows) != 2 or len(table.columns) != 6:
        raise ValueError("unexpected final-report PD-L1 table shape")
    values = (
        "PD-L1蛋白表达",
        "免疫组化",
        "{{ pdl1_antibody_display }}",
        "{{ pdl1_tps_display }}",
        "{{ pdl1_cps_display }}",
        "{{ pdl1_result_display }}",
    )
    for cell, value in zip(table.rows[1].cells, values):
        _replace_cell_text(cell, value)


def _set_hla_loop(table) -> None:
    _set_table_loop_expressions(
        table,
        "hla_display_rows",
        (
            "{{ row.locus }}",
            "{{ row.alleles }}",
            "{{ row.zygosity }}",
            "{% vm %}{{ hla_overall_zygosity }}",
        ),
    )


REQUIRED_MARKERS = (
    "{{ patient_name }}",
    "{{ sample_id }}",
    "{{ report_number }}",
    "{{ report_date_compact }}",
    "{{ targeted_drug_brand_summary }}",
    "{{ pdl1_summary_display }}",
    "{{ pdl1_antibody_display }}",
    "{{ pdl1_tps_display }}",
    "{{ pdl1_cps_display }}",
    "{{ pdl1_result_display }}",
    "{{ hla_overall_zygosity }}",
    "{{ tmb_detail_sentence }}",
    "{{ msi_detail_sentence }}",
    "{{ chemotherapy_summary_text }}",
    LEGACY_FIXED_PDL1_CLASSIFICATION_TEXT[:20],
    "{%tr for row in variants_2_1 %}",
    "{%tr for row in targeted_drug_tips %}",
    "{%tr for row in lung_guideline_drug_results %}",
    "{%tr for row in nccn_results %}",
    "{% if pdl1_use_reviewed_grading %}",
    "{%tr for row in hla_display_rows %}",
    "{%tr for row in immune_positive_results %}",
    "{%tr for row in immune_negative_results %}",
    "{%tr for row in immune_hyperprogression_results %}",
    "{%tr for row in chemotherapy_predictions %}",
    "{%tr for row in chemotherapy_regimen_predictions %}",
    "{%tr for row in chemotherapy_dosage_rows %}",
    "{%tr for row in irinotecan_safety_rows %}",
    "__PART3_MARKER__",
    "__PDL1_CASE_IMAGE__",
    "Gene List for MLseq (n=588)",
    REVIEW_DRAFT_NOTICE,
    # Fixed final-report content the report group asked for (2026-12-02).
    "非小细胞肺癌NCCN指南（2022 V3）",
    "非小细胞肺癌CSCO指南（2022）",
    "MSI 结果说明：",
    "*HLA-I分型综合评估结果：",
    "贝伐珠单抗",
)


def _validate_template(document: DocumentObject, forbidden_tokens) -> None:
    visible = "\n".join(
        [p.text for p in document.paragraphs]
        + [c.text for t in document.tables for r in t.rows for c in r.cells]
    )
    found = [token for token in forbidden_tokens if token in visible]
    if found:
        raise ValueError(f"template retains patient tokens: {found}")
    xml_text = "".join(node.text or "" for node in document.element.body.iter(qn("w:t")))
    missing = [m for m in REQUIRED_MARKERS if m not in visible and m not in xml_text]
    if missing:
        raise ValueError(f"template is missing required markers: {missing}")
    for _index, collection in DRUG_DETAIL_BINDINGS:
        if f"{{%tr for row in {collection} %}}" not in visible:
            raise ValueError(f"template is missing drug loop {collection}")


# 终稿 4.3 的 32 张药物表都取 Ct1000（rules/chemotherapy_detail.yaml），
# 曲氟尿苷、替莫唑胺两张原先没有 CtDrug 映射，这里补成循环表。
FINAL_EXTRA_DRUG_BINDINGS: tuple[tuple[int, str], ...] = (
    (33, "drug_trifluridine_tipiracil"),
    (34, "drug_temozolomide"),
)
FINAL_DRUG_ROW_EXPRESSIONS = (
    '{{ row.DrugDisplay or "" }}',
    '{{ row.Gene or "" }}',
    '{{ row.Locus or "" }}',
    '{{ row.Level or "" }}',
    '{{ row.Genotype or "" }}',
    '{{ row.Result or "" }}',
)


def merge_drug_label_cells(table) -> None:
    """首列按 row.DrugMerge 逐行纵向合并（docxtpl 的 {% vm %} 会整列合并，不按内容）。"""
    body = table.rows[-2]._tr  # 循环行：{%tr for %} / 本行 / {%tr endfor %}
    tc_pr = body.tc_lst[0].get_or_add_tcPr()
    for old in tc_pr.findall(qn("w:vMerge")):
        tc_pr.remove(old)
    merge = OxmlElement("w:vMerge")
    merge.set(qn("w:val"), "{{ row.DrugMerge or 'restart' }}")
    tc_pr._insert_vMerge(merge)


def append_chemo_analysis_rows(table, collection: str, analysis_tr) -> None:
    """表尾按需加报告组终稿的“结果解析”整行（无 Ct1000 标记时整行不出）。"""
    control = table.rows[-1]._tr
    for kind in ("if", "body", "endif"):
        tr = copy.deepcopy(analysis_tr if kind == "body" else control)
        for node in tr.iter():
            for attr in [a for a in node.attrib if a.endswith("}paraId") or a.endswith("}textId")]:
                del node.attrib[attr]
        table._tbl.append(tr)
        row = table.rows[-1]
        if kind == "body":
            _replace_cell_text(row.cells[0], f"结果解析：{{{{ {collection}_analysis }}}}")
            continue
        for cell in row.cells:
            _replace_cell_text(cell, "")
        _replace_cell_text(
            row.cells[0],
            f"{{%tr if {collection}_analysis %}}" if kind == "if" else "{%tr endif %}",
        )


def set_final_drug_detail_table(table, collection: str) -> None:
    analysis_tr = copy.deepcopy(table.rows[-1]._tr)
    if not _compact("".join(cell.text for cell in table.rows[-1].cells)).startswith("结果解析"):
        raise ValueError(f"final drug table {collection} has no 结果解析 row")
    table._tbl.remove(table.rows[-1]._tr)
    _set_table_loop_expressions(table, collection, FINAL_DRUG_ROW_EXPRESSIONS)
    merge_drug_label_cells(table)
    append_chemo_analysis_rows(table, collection, analysis_tr)


def build_template(source: Path, output: Path, scrub_manifest_path: Path) -> dict:
    scrub_manifest = _load_private_scrub_manifest(scrub_manifest_path)
    source_hash = _sha256(source)
    if source_hash != EXPECTED_REPAIRED_SOURCE_SHA256:
        raise ValueError(
            "lung588 final source changed; review before rebuilding: "
            f"expected={EXPECTED_REPAIRED_SOURCE_SHA256}, actual={source_hash}"
        )
    if scrub_manifest["source_sha256"] != source_hash:
        raise ValueError("private scrub manifest does not match the source")

    document = Document(source)
    tables = list(document.tables)
    if len(tables) != EXPECTED_TABLE_COUNT:
        raise ValueError(f"expected {EXPECTED_TABLE_COUNT} tables, found {len(tables)}")

    # Cover fields + review-draft banner (kept until the panel is promoted).
    _replace_front_matter(document)
    # 报告组 12-02 终版与 12-09 修改版均写“项目编码”。
    _replace_basic_information(tables[0], sample_label="项目编码：")

    # 1. 检测结果小结
    _set_table_loop_expressions(
        tables[1],
        "targeted_drug_tips",
        (
            "{{ row.gene_display }}",
            "{{ row.variant_site }}",
            "{{ row.benefit_drugs }}",
            "{{ row.caution_drugs }}",
        ),
    )
    _replace_paragraph_starting_with(
        document,
        "*本次共检出体细胞变异：",
        "*本次共检出体细胞变异：{{ total_variants_count }}个，其中与靶向药物"
        "用药相关的变异有：{{ drug_related_count }}个。",
    )
    _replace_paragraph_starting_with(
        document,
        "2. 上表涉及的已上市的药物名称及对应的商品名称：",
        "2. 上表涉及的已上市的药物名称及对应的商品名称：{{ targeted_drug_brand_summary }}",
    )
    _set_table_loop_expressions(
        tables[2],
        "lung_guideline_drug_results",
        ("{{ row.gene }}", "{{ row.drugs }}", "{{ row.clinical_note }}", "{{ row.result }}"),
    )
    _replace_biomarker_results(tables[3])
    _set_table_loop_expressions(
        tables[4],
        "chemotherapy_summary_rows",
        ("可考虑选择的临床药物/方案", "{{ row.summary_list }}"),
    )

    # 2. 靶向药物相关检测结果 (2.2 stays the final report's fixed table)
    _set_table_loop_expressions(
        tables[5],
        "variants_2_1",
        (
            "{{ row.gene }}",
            "{{ row.transcript }}",
            "{{ row.chr }}",
            "{{ row.exon }}",
            "{{ row.locus }}",
            "{{ row.var_type_cn }}",
            "{{ row.af_pct }}",
            "{{ row.benefit_drugs }}",
            "{{ row.caution_drugs }}",
        ),
        body_row_index=2,
    )
    _set_table_loop_expressions(
        tables[7],
        "nccn_results",
        ("{{ row.gene }}", "{{ row.content }}", "{{ row.result }}"),
    )

    # 3. 免疫治疗疗效评估: only case sentences change.
    _replace_paragraph_starting_with(
        document, "在本次检测范围内，该样本肿瘤突变负荷为", "{{ tmb_detail_sentence }}"
    )
    _replace_pdl1_table(tables[8])
    _remove_static_pdl1_image(document)
    pdl1_image_marker = _body_paragraph(document, PDL1_IMAGE_NOTICE)
    _replace_paragraph_text(pdl1_image_marker, "__PDL1_CASE_IMAGE__")
    caption = _insert_paragraph_after(document, pdl1_image_marker, "图1. 免疫组化：PD-L1")
    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption.paragraph_format.keep_with_next = True
    for run in caption.runs:
        run.font.size = Pt(9)
    # Item 4 (TPS/CPS grading criteria) stays as the final report's fixed text.
    if (
        _replace_inner_paragraphs_starting_with(
            document.element.body,
            "综合分析结果：",
            "综合分析结果：{{ pdl1_comprehensive_analysis }}",
        )
        < 1
    ):
        raise ValueError("PD-L1 comprehensive-analysis paragraph not found")
    from reportgen.core.processors.lung_final import clean_pdl1_boxes

    clean_pdl1_boxes(document)
    _replace_paragraph_starting_with(
        document, "依据本次检测结果，该肿瘤样本为", "{{ msi_detail_sentence }}"
    )
    _set_hla_loop(tables[10])
    for table, collection in zip(
        tables[11:14],
        (
            "immune_positive_results",
            "immune_negative_results",
            "immune_hyperprogression_results",
        ),
    ):
        _set_table_loop_expressions(
            table,
            collection,
            ("{{ row.gene }}", "{{ row.result }}", "{{ row.interpretation }}"),
        )

    # 4. 化疗
    chemo_summary = [
        p for p in document.paragraphs if (p.text or "").strip().startswith("化疗药物小结：")
    ]
    if len(chemo_summary) != 1:
        raise ValueError("chemotherapy summary paragraph changed")
    # 两份终稿：“化疗药物小结”加粗，冒号后留一个空格，结论文字不加粗。
    _set_paragraph_text_with_cjk_font(chemo_summary[0], "化疗药物小结")
    label_run = chemo_summary[0].runs[0]
    label_run.bold = True
    tail = copy.deepcopy(label_run._r)
    label_run._r.addnext(tail)
    tail_run = chemo_summary[0].runs[1]
    tail_run.text = "： {{ chemotherapy_summary_text }}"
    tail_run.bold = None
    _set_table_loop_expressions(
        tables[14],
        "chemotherapy_predictions",
        ("{{ row.drug }}", "{{ row.genes }}", "{{ row.efficacy }}", "{{ row.toxicity }}"),
    )
    _set_table_loop_expressions(
        tables[15],
        "chemotherapy_regimen_predictions",
        ("{{ row.regimen }}", "{{ row.genes }}", "{{ row.efficacy }}", "{{ row.toxicity }}"),
    )
    # 终稿该表方案名加粗（后面的用法用量表不加粗）。
    for run in tables[15].rows[-2].cells[0].paragraphs[0].runs:
        run.bold = True
    _set_table_loop_expressions(
        tables[16], "chemotherapy_dosage_rows", ("{{ row.regimen }}", "{{ row.dosage }}")
    )
    for table_index, collection in DRUG_DETAIL_BINDINGS + FINAL_EXTRA_DRUG_BINDINGS:
        set_final_drug_detail_table(tables[table_index], collection)
    _set_table_loop_expressions(
        tables[26],
        "irinotecan_safety_rows",
        ("{{ row.drug }}", "{{ row.result }}", "{{ row.dose_evaluation }}"),
    )
    _normalize_gene_list_table(tables[68])

    _remove_signature_artifacts(document)

    # 第三部分 is generated per case by the part3 processor. Keep the final's
    # numbered "基因变异解析" heading (list level 0 → "1.") so the generated
    # "靶向/免疫药物用药提示解析" heading continues as "2.".
    variant_heading = copy.deepcopy(_body_paragraph(document, "基因变异解析")._p)
    _collapse_between(
        document,
        "第三部分：基因变异及相应靶向/免疫药物解析",
        "3. 阅读说明",
        ("__PART3_MARKER__",),
    )
    _body_paragraph(document, "__PART3_MARKER__")._p.addprevious(variant_heading)
    _guard_pdl1_grading_paragraph(document)
    _anchor_page_breaks_on_headings(document)
    _prepare_historical_toc_seed(document)

    # Replace case tokens per innermost paragraph only.  Joining an outer
    # paragraph would merge a text box's mc:Choice and mc:Fallback copies into
    # one run and visibly duplicate the patient letter.
    for part in _story_parts(document):
        for paragraph in _iter_innermost_paragraphs(part.element):
            nodes = list(paragraph.iter(qn("w:t")))
            joined = "".join(node.text or "" for node in nodes)
            replaced = joined
            for old, new in scrub_manifest["replacements"]:
                replaced = replaced.replace(old, new)
            if nodes and replaced != joined:
                nodes[0].text = replaced
                for node in nodes[1:]:
                    node.text = ""
    _scrub_story_content(
        document,
        replacements=(),
        sensitive_tokens=scrub_manifest["sensitive_tokens"],
    )
    _stabilize_body_header_layout(document)
    _prune_unreferenced_images(document)
    document.core_properties.author = "ReportGen"
    document.core_properties.last_modified_by = "ReportGen"
    document.core_properties.title = "肺癌588基因+PD-L1报告组终版模板"
    document.core_properties.subject = "报告组2026-12-02终版蒸馏"
    document.core_properties.comments = ""
    _validate_template(document, scrub_manifest["forbidden_tokens"])

    output.parent.mkdir(parents=True, exist_ok=True)
    document.save(output)
    _normalize_zip_metadata(output)
    canonical = Document(output)
    canonical.save(output)
    _normalize_zip_metadata(output)
    _scan_package_tokens(output, scrub_manifest["forbidden_tokens"])
    rendered = Document(output)
    return {
        "source_sha256": source_hash,
        "output": str(output),
        "output_sha256": _sha256(output),
        "template_version": TEMPLATE_VERSION,
        "paragraph_count": len(rendered.paragraphs),
        "table_count": len(rendered.tables),
        "section_count": len(rendered.sections),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True, help="关系修复后的终版；不得提交。")
    parser.add_argument("--scrub-manifest", type=Path, required=True, help=".work 下私有清洗 JSON；不得提交。")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    result = build_template(
        args.source.resolve(), args.output.resolve(), args.scrub_manifest.resolve()
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    raise SystemExit(main())
