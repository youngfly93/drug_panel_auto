"""Presentation rules for the reviewed lung final layout, applied before case freeze."""

from __future__ import annotations

import re
from typing import Any

from reportgen.models.report_data import ReportData

_EVIDENCE_A = re.compile(r"[（(]\s*A\s*[）)]", re.I)


def _priority(row: dict[str, Any]) -> int:
    for field in ("benefit_drugs", "caution_drugs"):
        if _EVIDENCE_A.search(str(row.get(field + "_full") or row.get(field) or "")):
            return 0
    return 1


def _add_summary_rows(data: ReportData, *, base_path: str) -> None:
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
        site = str(row.get("locus") or "").strip()
        gaps.append({"gene": row["gene"], "variant_site": site, "gene_class": row["gene_class"]})
        rows.append({
            **gaps[-1], "transcript": row.get("transcript", ""),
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
    )
    data.set_field("targeted_drug_brand_summary", summary)
    data.set_field("targeted_drug_brand_warnings", warnings)


def apply_lung_final_layout(data: ReportData, *, base_path: str) -> None:
    _add_summary_rows(data, base_path=base_path)
    sample = str(data.get_field("sample_type") or "").strip()
    if "石蜡包埋组织" in sample:
        data.set_field("sample_type_display", sample.replace("石蜡包埋组织", "组织"))
    if not data.get_field("pdl1_use_reviewed_grading"):
        notice = str(data.get_field("pdl1_classification_notice") or "").removeprefix("4、")
        data.set_field("pdl1_classification_notice", "4、定性结果判定标准\n" + notice)


def revise_reference_columns(rows: list[dict], revision: dict) -> list[dict]:
    """Overlay the pilot reference columns. Measurement resolution stays in the panel engine."""
    indexed = {row["key"]: dict(row) for row in rows}
    refs = revision["source_refs"]
    for key, edits in revision["fixed_columns"].items():
        if not refs.get(key) or not set(edits) <= {"display", "drugs", "append_drugs", "insert_after"}:
            raise ValueError(f"固定参考表 {key} 缺少来源或修改了非展示列")
        row = indexed[key]
        for field in ("display", "drugs"):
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
