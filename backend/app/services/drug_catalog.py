"""A panel-specific inventory. Presence in this file never grants runtime eligibility."""

import csv
import io
import json
import re

from reportgen.rules.lung_final import load_report_group_part3

from app.services import knowledge_service as catalog

COLUMNS = {
    "layer": "资料类型",
    "gene": "基因",
    "transcript": "转录本",
    "c_hgvs": "核苷酸变化",
    "p_hgvs": "蛋白变化",
    "event": "事件或限定条件",
    "cancer": "癌种或适用范围",
    "benefit": "潜在获益药物及等级",
    "caution": "耐药或慎用药物及等级",
    "drug": "解析药名",
    "direction": "方向",
    "level": "变异分级",
    "evidence": "证据标注",
    "use": "项目使用条件",
    "requires": "临床条件原文",
    "review": "审核状态",
    "analysis": "变异解析",
    "relation": "变异与药物关联",
    "clinical": "药物疗效解析",
    "panel": "查询项目",
    "source": "数据来源",
    "revision": "来源版本",
    "id": "条目编号",
}


def lines(value):
    if isinstance(value, (list, tuple)):
        return "\n".join(str(v) for v in value if v)
    return str(value or "").strip()


def inventory(panel_id: str):
    package = catalog._get_panel_package(panel_id)
    context = catalog.load_targeted_drug_rule_context(package)
    drug_texts, warnings = catalog._overlay_entries(package, "drug")
    if warnings and warnings != ["Panel 未声明 reviewed overlay。"]:
        raise ValueError("项目解析来源存在异常，请核查知识库后再导出")
    base_enabled = context.get("enabled") and context.get("base_db_enabled", True)
    for layer, entries in [
        ("项目药物规则", catalog._targeted_drug_rule_entries(package, context)),
        ("项目药物解析", drug_texts),
        ("基础药物候选", catalog._base_targeted_drug_entries(panel_id, context)),
        ("基础药物解析", catalog._base_drug_narrative_entries(panel_id)),
    ]:
        for entry in entries:
            review, source, content = entry["review"], entry["provenance"], entry["content"]
            if layer == "基础药物候选":
                use = "按项目、来源与癌种过滤" if base_enabled else "本项目关闭基础药物匹配"
            elif layer == "基础药物解析":
                use = "基础文本，须核对癌种和位点"
            elif not review.get("runtime_eligible") or (
                layer == "项目药物规则" and not context.get("enabled")
            ):
                use = "未启用"
            else:
                use = "按项目规则匹配，须复核适用条件"
            if review.get("status") == "provisional_runtime":
                use += "，待二次审核"
            yield dict(
                layer=layer,
                panel=panel_id,
                id=entry["entry_id"],
                gene=entry["gene"],
                transcript=content.get("transcript"),
                requires=json.dumps(content["context_requirements"], ensure_ascii=False)
                if content.get("context_requirements")
                else "",
                c_hgvs=entry["c_hgvs"],
                p_hgvs=entry["p_hgvs"],
                use=use,
                review=review.get("status"),
                level=content.get("variant_level"),
                benefit=content.get("benefit_drugs"),
                caution=content.get("caution_drugs"),
                drug=content.get("drug_name"),
                direction=content.get("drug_type"),
                relation=content.get("relation"),
                clinical=content.get("clinical"),
                analysis=content.get("clinical_significance"),
                evidence=[
                    content.get(k)
                    for k in ("evidence_level", "cgi_evidence_level", "civic_amp_category")
                ],
                cancer=content.get("cancer_scope") or content.get("cancer_context"),
                event=content.get("event") or content.get("applicability"),
                source=[
                    source.get(k)
                    for k in ("origin_panel_id", "source_id", "source_db", "row_number")
                ],
                revision=source.get("revision"),
            )
    part3 = load_report_group_part3(package)
    for i, block in enumerate(part3.get("drug_blocks", []), 1):
        for j, item in enumerate(block["items"], 1):
            yield dict(
                layer="终稿药物解析",
                panel=panel_id,
                id=f"block-{i}-{j}",
                **{
                    key: [v[key] for v in block["variants"]]
                    for key in ("gene", "transcript", "c_hgvs", "p_hgvs")
                },
                use="整组位点、转录本及药物须一致",
                review="报告组终稿原文",
                drug=item["drug_name"],
                direction="benefit",
                relation=item["relation"],
                clinical=item["clinical"],
                source=part3["rule_id"],
                revision=part3["version"],
            )
    for i, item in enumerate(part3.get("variant_analyses", []), 1):
        yield dict(
            layer="终稿变异解析",
            panel=panel_id,
            id=f"analysis-{i}",
            gene=item["gene"],
            transcript=item["transcript"],
            c_hgvs=item["c_hgvs"],
            p_hgvs=item["p_hgvs"],
            analysis=item["paragraphs"],
            use="转录本及位点须一致",
            review="报告组终稿原文",
            source=part3["rule_id"],
            revision=part3["version"],
        )


def excel_text(value):
    value = lines(value)
    return (
        "'" + value
        if re.match(r"^[\s\ufeff]*[=+@\-]", value) and value not in ("-", "--")
        else value
    )


def export_csv(records) -> bytes:
    output = io.StringIO(newline="")
    writer = csv.writer(output, quoting=csv.QUOTE_ALL)
    writer.writerow(COLUMNS.values())
    for item in records:
        writer.writerow(excel_text(item.get(key)) for key in COLUMNS)
    return output.getvalue().encode("utf-8-sig")
