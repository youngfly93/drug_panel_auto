#!/usr/bin/env python3
# 步骤: 将子宫内膜癌 29 基因旧母版中的病例段落替换为评审稿字段
# 上游: panels/endometrial_29/templates/endometrial_29_golden_template_v0.docx
# 输出: panels/endometrial_29/templates/endometrial_29_review_v1.docx 与 rules/assayed_genes.yaml
# 种子: 无，锁定源文件哈希，确定性构建
"""Keep the original styles and educational appendix, never copy case results."""
import hashlib
import sys
from pathlib import Path

import yaml
from docx import Document
from docx.oxml.ns import qn
from docx.table import Table
from docx.text.paragraph import Paragraph

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.build_expansion_draft_packages import (  # noqa: E402
    _clean_draft_breaks,
    _prune_unreferenced_images,
    insert_review_banner,
    rebuild_loop_table,
    replace_cell_text,
    replace_paragraph_text,
    strip_core_properties_and_custom_xml,
    unique_row_cells,
)
from scripts.scan_hardcoded_literals import scan_docx  # noqa: E402

PANEL = ROOT / "panels/endometrial_29"
SOURCE_SHA = "2779032b08de3dab75c602c7100678bfc40451a822fcc8048913bce5939ebcdb"


def build() -> None:
    source = PANEL / "templates/endometrial_29_golden_template_v0.docx"
    if hashlib.sha256(source.read_bytes()).hexdigest() != SOURCE_SHA:
        raise ValueError("母版已变化，需复核各章节锚点。")
    doc = Document(source)
    body = doc._element.body
    elements = list(body)
    if len(elements) != 369:
        raise ValueError("母版结构不符。")

    def paragraph(index, content):
        p = Paragraph(elements[index], doc)
        # Drop cached fields, drawings, hyperlinks and stale run text, preserving section breaks.
        if list(elements[index].iter(qn("w:fldChar"))) or index == 136:
            p.clear()
        replace_paragraph_text(p, content)

    genes = [cell.text.strip() for row in Table(elements[339], doc).rows[1:]
             for cell in row.cells if cell.text.strip()]
    if len(set(genes)) != 29:
        raise ValueError("附录未完整列出 29 个基因。")
    (PANEL / "rules/assayed_genes.yaml").write_text(yaml.safe_dump({
        "schema_version": "1.0", "panel_id": "endometrial_29", "rule_id": "assayed_genes",
        "version": "0.1.0", "status": "draft", "updated": "2026-12-12",
        "source_sha256": SOURCE_SHA, "genes": genes,
    }, sort_keys=False), encoding="utf-8")

    paragraph(41, "尊敬的 {{ patient_name }}")
    paragraph(79, "本次送检样本为 {{ sample_type }}。检测项目为 {{ project_name }}。")
    replace_cell_text(Table(elements[76], doc).cell(0, 3), "{{ gender }}")
    qc = Table(elements[89], doc)
    for row, key in enumerate(("dna_amount", "avg_depth", "mapping_rate", "q30", "qc_overall"), 1):
        cells = unique_row_cells(qc.rows[row])
        replace_cell_text(cells[2] if len(cells) >= 3 else cells[-1], "{{ " + key + " }}")
    # The v0 contents had cached page numbers and links into case-specific paragraphs.
    for i, title in enumerate(("第一部分　检测报告摘要", "第二部分　微卫星不稳定性检测",
                               "第三部分　基因变异与遗传风险", "第四部分　附录"), 48):
        paragraph(i, title)
    paragraph(98, "样本编号 {{ sample_id }}　报告编号 {{ report_number }}")
    paragraph(104, "变异记录共 {{ endo_variants | length }} 条，详见第三部分。")
    paragraph(108, "胚系记录共 {{ endo_germline | length }} 条，见遗传性肿瘤风险提示。")
    paragraph(121, "分子分型结果　{{ endo_subtype }}")
    paragraph(124, "遗传风险提示　{{ endo_risk }}")
    paragraph(130, "检测范围与结果说明")
    paragraph(131, "本稿逐项转录来源表。未提供的结果不能视作阴性，分型及用药结论需复核。")
    paragraph(136, "检测与复核签字　待复核")
    paragraph(139, "微卫星不稳定性检测结果　{{ msi_result }}")
    paragraph(142, "{{ endo_msi_note }}")
    paragraph(159, "1. 基因变异及相关药物信息")
    paragraph(160, "本表仅列示来源表中属于本项目基因清单的记录，用药信息按原始记录转录。")
    paragraph(173, "结果解读　{{ endo_risk }}")
    paragraph(185, "3. 检测结果解析")
    paragraph(187, "{{ endo_interpretation }}")
    paragraph(192, "4. 用药提示")
    paragraph(193, "{{ endo_drug_note }}")

    for index, key, cols in (
        (161, "endo_variants", ("gene", "transcript", "chromosome", "exon", "locus",
                                "kind", "frequency", "benefit", "caution")),
        (170, "endo_germline", ("gene", "transcript", "chromosome", "coding", "protein",
                                "genotype", "kind")),
    ):
        table = Table(elements[index], doc)
        for merge in list(table.rows[2]._tr.iter(qn("w:vMerge"))):
            merge.getparent().remove(merge)
        rebuild_loop_table(table, 2, "for item in " + key, ["{{ item." + c + " }}" for c in cols])

    # Whitelist only the titles and rewritten result blocks between the summary and appendix.
    keep = {97, 98, 104, 108, 121, 124, 130, 131, 136, 137, 138, 139, 141, 142,
            157, 159, 160, 161, 169, 170, 173, 185, 187, 192, 193}
    for index in list(range(52, 73)) + list(range(97, 272)):
        if index not in keep:
            body.remove(elements[index])
    from scripts.review_template_toc import install_review_toc
    install_review_toc(doc)
    # The old engineering banner is superseded by the common review notice.
    if "B-track" in "".join(x.text or "" for x in elements[0].iter(qn("w:t"))):
        body.remove(elements[0])
    insert_review_banner(doc)
    _clean_draft_breaks(doc)
    _prune_unreferenced_images(doc)
    target = PANEL / "templates/endometrial_29_review_v1.docx"
    doc.save(target)
    strip_core_properties_and_custom_xml(target, set())
    if scan_docx(target, []).hard:
        raise ValueError("发现应移除的病例标识或静态变异。")


if __name__ == "__main__":
    build()
