"""Presentation rules for the reviewed lung final layout, applied before case freeze."""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from reportgen.models.report_data import ReportData
from reportgen.rules.schema import load_rule_yaml

_EVIDENCE_A = re.compile(r"[（(]\s*A\s*[）)]", re.I)


def _priority(row: dict[str, Any]) -> int:
    for field in ("benefit_drugs", "caution_drugs"):
        if _EVIDENCE_A.search(str(row.get(field + "_full") or row.get(field) or "")):
            return 0
    return 1


def _add_summary_rows(data: ReportData, *, base_path: str, brand_display: dict) -> None:
    from reportgen.core.template_bridge_358 import (
        _build_targeted_drug_brand_summary_result,
        _row_variant_identity,
        _sort_rows_by_variant_order,
    )

    # Keep actual drug matches separate. A detected site without an eligible
    # rule is still reportable, but cannot increase the drug/immune counts.
    tips = data.get_table("targeted_drug_tips") or []
    rows = [dict(row) for row in tips]
    seen = {_row_variant_identity(row) for row in rows}
    gaps = []
    details = data.get_table("variants_2_1") or []
    for row in details:
        identity = _row_variant_identity(row)
        if row.get("gene_class") not in {"Ⅰ类", "Ⅱ类"} or identity in seen:
            continue
        if not identity[0] or not (identity[1] or identity[2]):
            continue
        seen.add(identity)
        site = str(row.get("locus") or row.get("variant_site") or "").strip()
        c_hgvs = str(row.get("cHGVS") or row.get("c_hgvs") or "").strip()
        p_hgvs = str(row.get("pHGVS") or row.get("p_hgvs") or "").strip()
        if not site:
            site = ",\n".join(x for x in (c_hgvs, p_hgvs) if x)
        gaps.append({
            "gene": row["gene"], "variant_site": site, "gene_class": row["gene_class"],
            "transcript": row.get("transcript", ""),
            **({"c_hgvs": c_hgvs} if c_hgvs else {}),
            **({"p_hgvs": p_hgvs} if p_hgvs else {}),
        })
        rows.append({
            **gaps[-1],
            "benefit_drugs": "--", "caution_drugs": "--",
        })
    rows = _sort_rows_by_variant_order(rows, data.get_table("all_variants") or [])
    # Stable sort keeps the existing grouped VAF order within each tier.
    rows.sort(key=_priority)
    previous = None
    for row in rows:
        row["gene_display"] = "" if previous == row["gene"] else row["gene"]
        previous = row["gene"]
    data.set_table("targeted_summary_rows", rows)
    data.set_table("targeted_evidence_gaps", gaps)
    data.set_table("variants_2_1", sorted(details, key=_priority))
    summary, warnings = _build_targeted_drug_brand_summary_result(
        [{key: row.get(key + "_full") or row.get(key)
          for key in ("benefit_drugs", "caution_drugs")} for row in rows],
        base_path=base_path,
        brand_display=brand_display,
    )
    data.set_field("targeted_brand_includes_alias", any(
        f"{drug}[" in summary for drug in brand_display.get("aliases", {})
    ))
    data.set_field("targeted_drug_brand_summary", summary)
    data.set_field("targeted_drug_brand_warnings", warnings)


def _review_decision(entry, data, contract):
    from reportgen.rules.targeted_drugs import evaluate_required_clinical_context

    scope = entry["evidence_scope"]
    if scope not in {"other_cancer", "insufficient_variant_evidence", "label_with_context"}:
        raise ValueError("待核对药物的证据范围无效")
    decision = {"status": scope, "checks": []}
    if scope != "label_with_context":
        return decision
    fields = entry.get("required_context_fields") or []
    if not fields or set(fields) != set(entry.get("context_requirements") or {}):
        raise ValueError("药品说明书缺少适用条件")
    result = evaluate_required_clinical_context(
        entry, clinical_context=data.context, contract=contract,
    )
    unresolved = []
    for reason in result.reasons:
        code, _, field = reason.partition(":")
        label = (contract.get("fields") or {}).get(field, {}).get("label", field)
        state = {
            "CONTEXT_VALUE_MISSING": "未填写", "CONTEXT_VALUE_UNCERTAIN": "未确认",
            "CONTEXT_OUT_OF_SCOPE": "不在资料适用范围", "CONTEXT_VALUE_INVALID": "值无效",
        }.get(code, "需核对规则")
        unresolved.append({"field": field, "label": label or "临床条件", "state": state})
    if (data.get_field("diagnosis_review") or {}).get("state") in {"conflict", "missing"}:
        unresolved.append({"field": "clinical_diagnosis", "label": "临床诊断", "state": "来源待复核"})
    # Meeting label prerequisites does not supply an independent clinical review.
    decision["status"] = "context_pending" if unresolved else "secondary_review_required"
    decision["checks"] = unresolved
    return decision


def _attach_review_sources(data: ReportData, rules: dict, contract: dict) -> None:
    """Only annotate QA gaps. A historical source cannot grant a drug match."""
    from reportgen.core.template_bridge_358 import _variant_override_matches

    gaps = data.get_table("targeted_evidence_gaps")
    if not gaps or not rules:
        return
    fields = ("source", "candidate", "citation", "url", "reason", "review_id",
              "evidence_scope", "reviewed_on")
    seen_ids = set()
    for entry in rules.get("review_only_associations", []):
        if (entry.get("runtime_eligible") is not False or entry.get("review_id") in seen_ids
                or not all(entry.get(k) for k in (*fields, "gene", "transcript",
                                                  "c_hgvs", "p_hgvs", "variant_level"))):
            raise ValueError("待核对药物条目缺少位点范围、来源或隔离标记")
        seen_ids.add(entry["review_id"])
        for gap in gaps:
            # The displayed event and the structured HGVS fields must agree.
            if any(gap.get(key) and gap[key] != entry[key] for key in ("c_hgvs", "p_hgvs")):
                continue
            if _variant_override_matches(
                entry, gap["gene"], locus=gap["variant_site"],
                transcript=gap.get("transcript", ""), gene_class=gap["gene_class"],
            ):
                source = {k: entry[k] for k in fields}
                source["review"] = _review_decision(entry, data, contract)
                gap.setdefault("review_sources", []).append(source)
    data.set_table("targeted_evidence_gaps", gaps)


def _check_diagnosis(data: ReportData) -> None:
    receipt = data.get_field("ihc_record") or {}
    if receipt.get("source") != "ihc_workbook":
        return

    def value(raw):
        text = unicodedata.normalize("NFKC", str(raw or "")).strip()
        return "" if text in {"-", "--", "未提供", "未填写", "未知"} else text

    ihc = value(receipt.get("diagnosis"))
    originals = [value(x) for x in receipt.get("ngs_diagnoses", [])]
    if not ihc and not originals:
        return
    clinical = value(data.get_field("clinical_diagnosis"))
    sources = {re.sub(r"\s+", "", x) for x in [ihc, *originals] if x}
    # 报告组 12-09 修改版：临床信息只写“肺癌”、送样表写明病理亚型（如肺腺癌）时，
    # 以送样表的细分诊断展示；两个具体诊断互相矛盾时仍标记待复核。
    if re.sub(r"\s+", "", clinical) == "肺癌" and len(sources) == 1:
        refined = next(iter(sources))
        if refined.startswith("肺") and refined.endswith("癌") and refined != "肺癌":
            data.set_field("clinical_diagnosis_display", refined)
            clinical = refined
    distinct = {re.sub(r"\s+", "", x) for x in [clinical, ihc, *originals] if x}
    if not clinical:
        status = "missing"
    elif len(distinct) == 1:
        status = "consistent"
    else:
        status = "conflict"
    data.set_field("diagnosis_review", {
        "state": status, "clinical": clinical, "ihc": ihc,
        "sheet": receipt.get("sheet"), "row": receipt.get("row"),
        **({"ngs": originals} if originals else {}),
    })
    if status != "consistent":
        source = "原始资料" if originals else "送样表"
        data.set_field("clinical_diagnosis_display", (
            f"{clinical}（与{source}不一致，待复核）" if clinical else f"未填写（请核对{source}）"
        ))


def apply_lung_final_layout(data: ReportData, *, base_path: str, panel_package=None) -> None:
    rules = {}
    contract = {}
    if getattr(panel_package, "panel_id", None) == "lung_588_pdl1":
        rules = dict(load_rule_yaml(panel_package.resolve_rule_file("drugs")))
        if rules.get("panel_id") != panel_package.panel_id:
            raise ValueError("药物来源与项目不一致")
        raw = load_rule_yaml(panel_package.resolve_rule_file("clinical_context"))
        if raw.get("panel_id") != panel_package.panel_id:
            raise ValueError("临床条件与项目不一致")
        contract = raw["clinical_context_contract"]
    _add_summary_rows(
        data, base_path=base_path,
        brand_display=rules.get("drug_rules", {}).get("brand_display", {}),
    )
    _check_diagnosis(data)
    _attach_review_sources(data, rules, contract)
    sample = str(data.get_field("sample_type") or "").strip()
    parts = [x.strip() for x in re.split(r"[,，、;；]", sample) if x.strip()]
    aliases = {"石蜡包埋组织": "组织", "外周血": "血液"}
    if any(part in aliases for part in parts):
        data.set_field("sample_type_display", "、".join(aliases.get(x, x) for x in parts))
    elif "石蜡包埋组织" in sample:
        data.set_field("sample_type_display", sample.replace("石蜡包埋组织", "组织"))
    for row in data.get_table("chemotherapy_summary_rows") or []:
        if isinstance(row.get("summary_list"), str):
            row["summary_list"] = row["summary_list"].removeprefix("有")
    # 报告组 12-09 第 23 条：无论是否判定，“4、定性结果判定标准”整段固定展示；
    # 用药提示框内容都保留，阴性显示匹配度可能较低，阳性显示匹配度可能较高。
    data.set_field("pdl1_use_reviewed_grading", True)
    result = str(data.get_field("pdl1_result") or "").strip()
    if result and result not in {"未提供", "待补充"}:
        from reportgen.core.report_generator import pdl1_match_analysis

        data.set_field("pdl1_comprehensive_analysis", pdl1_match_analysis(result))


def revise_reference_columns(rows: list[dict], revision: dict) -> list[dict]:
    """Overlay the pilot reference columns. Measurement resolution stays in the panel engine."""
    indexed = {row["key"]: dict(row) for row in rows}
    refs = revision["source_refs"]
    for key, edits in revision["fixed_columns"].items():
        if not refs.get(key) or not set(edits) <= {
            "display", "drugs", "append_drugs", "insert_after", "undetected_result",
        }:
            raise ValueError(f"固定参考表 {key} 缺少来源或修改了非展示列")
        row = indexed[key]
        for field in ("display", "drugs", "undetected_result"):
            if field in edits:
                row[field] = edits[field]
        if additions := edits.get("append_drugs"):
            drugs = row["drugs"].splitlines()
            anchor = edits.get("insert_after")
            position = drugs.index(anchor) + 1 if anchor else len(drugs)
            drugs[position:position] = additions
            row["drugs"] = "\n".join(dict.fromkeys(drugs))
    for row in revision.get("additional_rows", []):
        key = row["key"]
        if key in indexed or not refs.get(key) or "result" in row or "检测结果" in row:
            raise ValueError(f"固定参考表 {key} 行重复、缺少来源或带入预填检测结果")
        indexed[key] = dict(row)
    for row in indexed.values():
        if row.get("result_mode") == "fusion":
            row["require_fusion_source"] = True
    return list(indexed.values())
