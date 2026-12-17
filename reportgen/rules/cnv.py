"""Source-preserving CNV display, without copy-number thresholds or dosing rules."""

from typing import Any, Mapping

from reportgen.models.excel_data import ExcelDataSource


def source_status(row: Mapping[str, Any]) -> str:
    for key in ("Status", "status", "Cnvkit"):
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    # Legacy workbooks may provide only a numeric copy number. Preserve the
    # field label and value for review; do not invent a calling threshold.
    copy_number = row.get("CopyNumber")
    if copy_number is not None and str(copy_number).strip():
        return f"CopyNumber={str(copy_number).strip()}"
    return "未提供"


def cnv_kind(row: Mapping[str, Any]) -> str:
    """Only explicit call words are interpretable; 0/1 and gain are not AMP."""
    status = source_status(row).casefold()
    if status in {"amp", "amplification", "amplified", "扩增"}:
        return "amp"
    if status in {"gain", "增益", "增加"}:
        return "gain"
    if status in {"loss", "del", "deletion", "缺失", "丢失"}:
        return "loss"
    if status in {"neutral", "normal", "diploid", "中性", "正常"}:
        return "neutral"
    return "unknown"


_NO_EVIDENCE = {
    "missing_sheet": "未提供 Cnv 工作表",
    "unavailable": "Cnv 工作表不可用",
    "empty": "Cnv 工作表仅有表头",
    "no_match": "Cnv 工作表未列出该基因",
}


def cnv_observation(
    source: ExcelDataSource, gene: str, *, panel_id: str = "", template_id: str = "",
) -> dict[str, Any]:
    """Keep missing input, explicit calls and contradictory evidence distinct."""
    gene = gene.strip().upper()
    table = source.get_table_data("Cnv")
    parse = source.metadata.get("cnv_parse") or {}
    rows = [
        row for row in table
        if str(row.get("Gene") or row.get("gene") or "").strip().upper() == gene
    ]
    if not rows:
        if "Cnv" not in source.sheet_names and "Cnv" not in source.table_data:
            state = "missing_sheet"
        elif parse.get("status") == "unavailable" or "Cnv" not in source.table_data:
            state = "unavailable"
        else:
            state = "no_match" if table else "empty"
            # Only the reviewed final layout may use an explicitly attested
            # negative export. Column names do not establish QC or gene coverage.
            calls = [b for b in parse.get("blocks") or [] if b.get("kind") == "calls"]
            coverage = parse.get("validated_coverage") or {}
            if (
                panel_id == "lung_588_pdl1" and template_id == "lung_588_pdl1_final_v2"
                and parse.get("status") == "parsed" and len(calls) == 1
                and isinstance(coverage, Mapping) and coverage.get("qc_passed") is True
                and coverage.get("unlisted_means_negative") is True
                and isinstance(coverage.get("genes"), (tuple, list, set))
                and gene in coverage["genes"]
            ):
                return {"state": state, "records": [], "review": "", "negative_basis": {
                    "rule": "calls_block_without_gene",
                    "header_rows": [b.get("header_row") for b in calls],
                    "call_rows": parse.get("call_rows", 0),
                }}
        return {"state": state, "records": [], "review": f"CNV未提供（{_NO_EVIDENCE[state]}），无法判定；待复核"}

    # The reader gives calls precedence. Retain separate summary coordinates
    # without inferring a biological call from numeric flags or comparing scales.
    if any(row.get("_source_block") == "calls" for row in rows):
        summaries = [
            row for row in source.get_table_data("Cnv_summary")
            if str(row.get("Gene") or "").strip().upper() == gene
        ]
    else:
        summaries = []
    # A single export row may contain both a called status and a Cnvkit
    # classification. Keep disagreeing explicit calls at their original row.
    # Numeric flags and copy numbers have no interpretation here.
    observations = [*rows, *summaries]
    for row in [*rows, *summaries]:
        primary = cnv_kind(row)
        secondary = cnv_kind({"Cnvkit": row.get("Cnvkit")})
        if "unknown" not in {primary, secondary} and primary != secondary:
            observations.append({
                "_source_row": row.get("_source_row"),
                "_source_block": row.get("_source_block", "Cnv"), "Cnvkit": row["Cnvkit"],
            })
    kinds = {cnv_kind(row) for row in rows}
    kinds.update(cnv_kind(row) for row in observations if cnv_kind(row) != "unknown")
    state = next(iter(kinds)) if len(kinds) == 1 else "conflict"
    records = [
        {"row": row.get("_source_row"), "block": row.get("_source_block", "Cnv"),
         "kind": cnv_kind(row),
         "field": next((key for key in ("Status", "status", "Cnvkit", "CopyNumber")
                        if row.get(key) is not None and str(row[key]).strip()), None)}
        for row in observations
    ]
    review = ""
    if state != "neutral":
        label = {"amp": "扩增", "gain": "增益", "loss": "缺失", "unknown": "未解释状态",
                 "conflict": "状态不一致"}[state]
        statuses = "、".join(dict.fromkeys(source_status(row) for row in observations))
        review = f"CNV：{label}（源表 {statuses}）；扩增判定及临床意义待复核"
    return {"state": state, "records": records, "review": review}


def cnv_review_text(source: ExcelDataSource, gene: str) -> str:
    return cnv_observation(source, gene)["review"]


def cnv_source_summary(observations: Mapping[str, dict[str, Any]]) -> dict[str, Any]:
    """Publish only coordinates, categorical states and next steps."""
    pending = [gene for gene, item in observations.items() if item["review"]]
    reasons = dict.fromkeys(observations[g]["state"] for g in pending)
    messages = []
    for reason in reasons:
        genes = [g for g in pending if observations[g]["state"] == reason]
        why = _NO_EVIDENCE.get(reason) or (
            "Cnv 来源记录冲突" if reason == "conflict" else "Cnv 有待核对的记录"
        )
        messages.append(why + "（" + "、".join(genes) + "）")
    if pending:
        messages.append("请核对原始导出表及检测范围，无法据此确认阴性、扩增或免疫相关结论。")
    return {
        "sheet": "Cnv", "review_genes": pending, "message": "；".join(messages),
        "conflict_genes": [g for g in pending if observations[g]["state"] == "conflict"],
        "state": (next(iter(reasons)) if len(reasons) == 1 else "mixed" if pending else "neutral"),
        "genes": {gene: {"state": item["state"], "records": item["records"],
                         **({"negative_basis": item["negative_basis"]}
                            if item.get("negative_basis") else {})}
                  for gene, item in observations.items()},
        "negative_genes": [g for g, item in observations.items() if item.get("negative_basis")],
    }
