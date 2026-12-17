"""Panel-scoped safety policies for patient-visible Part-3 narratives."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from reportgen.knowledge.history import HistoryCatalog, compact, digest, matched_terms

GENE_ANALYSIS_FIELDS = ("mutation_analysis", "mutation_narrative", "fixed_domain_text")
DRUG_TEXT_FIELDS = ("relation", "clinical")
ISOLATE = "suppress_unsafe_fields"


def _restricted_citations(text, lookup, terms):
    """Check the titles that rebuild_references will insert for this field."""
    hits = {}
    for group in re.findall(r"\[([^\]]+)\]", text):
        for token in re.split(r"[，,;；、]+", group):
            token = token.strip()
            if re.fullmatch(r"0*\d{5,9}", token):
                key, kind = str(int(token)), "pmid"
            elif re.fullmatch(r"(?:NCT|CTR|ChiCTR)\d+", token, re.I):
                key, kind = token.upper(), "trial"
            else:
                continue
            title = (lookup.get(kind) or {}).get(key)
            if title and (matches := matched_terms(title, terms)):
                hits[key] = matches
    return hits


def resolve_part3_policy(policy, *, isolate: bool = False) -> dict:
    """Resolve a request-local policy. A request may only increase isolation."""
    policy = dict(policy or {})
    scan = dict(policy.get("cross_cancer_residual_scan") or {})
    if not policy.get("enabled", True) or not scan.get("enabled"):
        if isolate:
            raise ValueError("当前项目未配置第三部分跨癌种扫描，无法生成隔离稿。")
        return policy
    action = scan.get("runtime_action") or "warn_only"
    terms = list(dict.fromkeys(str(t).strip() for t in scan.get("terms") or [] if compact(t)))
    if not terms or action not in {"warn_only", ISOLATE}:
        raise ValueError("第三部分跨癌种扫描缺少有效词表或操作配置。")
    if isolate:
        action = ISOLATE
        scan["severity"] = "fail"
    if action == ISOLATE and matched_terms(scan.get("suppressed_text"), terms):
        raise ValueError("隔离提示文字含受限癌种词。")
    scan.update(runtime_action=action, terms=terms)
    policy["cross_cancer_residual_scan"] = scan
    return policy


def apply_part3_cross_cancer_policy(
    report_data: Any,
    part3_policy: Mapping[str, Any] | None,
    *,
    history: HistoryCatalog | None = None,
) -> dict[str, Any]:
    """Inventory before modifying the draft. Never mutate the source or a sibling case."""
    policy = resolve_part3_policy(part3_policy)
    scan = policy.get("cross_cancer_residual_scan") or {}
    if not policy.get("enabled", True) or not scan.get("enabled"):
        return {"enabled": False, "suppressed_field_count": 0, "rows": []}

    action = scan["runtime_action"]
    isolate = action == ISOLATE
    terms = scan["terms"]
    notice = str(scan.get("suppressed_text") or "该段历史知识的适用范围尚未核实，待复核。").strip()
    hits = []
    # 报告组终稿逐字原文（如肺癌终稿里的“结直肠癌”获批适应症）只按整段豁免。
    approved = {compact(x) for x in report_data.get_field("part3_report_group_paragraphs") or []}
    lookup = report_data.get_field("reference_lookup") or {}

    def collect(table, index, row, field, selected=None):
        text = str(row.get(field) or "").strip()
        scanned = "\n".join(p for p in text.split("\n") if compact(p) not in approved)
        direct_matches = matched_terms(scanned, terms)
        citations = _restricted_citations(scanned, lookup, terms)
        matches = list(dict.fromkeys(direct_matches + [t for ts in citations.values() for t in ts]))
        if not text or not (matches or selected):
            return False
        gene = str(row.get("gene") or "").strip().upper()
        sources = []
        if selected:
            sources = [{**selected, "match": "selected"}]
        elif history:
            # A title may supply the restricted word. Its identifier, rather
            # than the title itself, appears in the source workbook cell.
            anchors = direct_matches or list(citations)
            sources = history.candidates(gene, field, text, anchors, row.get("_kb_rows"))
        fingerprint = digest(compact(text))
        # A single source can feed both the composed and narrative fields and
        # be encountered in many templates. Keep candidates distinct from proof.
        if len(sources) == 1:
            key = sources[0]["source_id"]
        else:
            key = digest(f"{gene}|{field}|{fingerprint}")
        hits.append({
            "table": table, "row_index": index, "gene": gene, "field": field,
            "matched_terms": matches,
            "reason": "source_scope" if selected else ("term" if direct_matches else "citation_scope"),
            **({"restricted_citations": sorted(citations)} if citations else {}),
            "content_sha256": fingerprint, "issue_id": key, "sources": sources,
        })
        return True

    genes = [dict(row) for row in report_data.get_table("gene_knowledge_sections")]
    for index, row in enumerate(genes):
        table = "gene_knowledge_sections"
        selected = row.pop("_legacy_cancer_source", None)
        if collect(table, index, row, "intro") and isolate:
            row["intro"] = notice
        unsafe = {
            field for field in GENE_ANALYSIS_FIELDS
            if collect(table, index, row, field,
                       selected if field != "fixed_domain_text" else None)
        }
        if not isolate or not unsafe:
            continue
        domain = str(row.get("fixed_domain_text") or "").strip()
        narrative = str(row.get("mutation_narrative") or "").strip()
        if "fixed_domain_text" in unsafe:
            row["fixed_domain_text"] = ""
            domain = notice
        if "mutation_narrative" in unsafe:
            # A reviewed lung paragraph can share a field with an unreviewed
            # historical reference. Keep only complete, already selected
            # paragraphs after the panel overlay has replaced the legacy source.
            keep = [p for p in narrative.splitlines()
                    if not selected and compact(p) and compact(p) in approved]
            narrative = "\n".join(keep) or notice
            if keep and domain != notice:
                narrative = notice + "\n" + narrative
            row["mutation_narrative"] = narrative
        if unsafe == {"mutation_analysis"}:
            row["mutation_analysis"] = notice
        else:
            row["mutation_analysis"] = "\n".join(dict.fromkeys(filter(None, (domain, narrative))))
    if genes:
        report_data.set_table("gene_knowledge_sections", genes)

    main = "drug_analysis_sections"
    split = {key: f"drug_{key}_sections" for key in ("benefit", "caution", "research")}
    for table in ([main] if report_data.get_table(main) else split.values()):
        rows = [dict(row) for row in report_data.get_table(table)]
        for index, row in enumerate(rows):
            for field in DRUG_TEXT_FIELDS:
                if collect(table, index, row, field) and isolate:
                    row[field] = notice
            row.pop("_kb_rows", None)
        if rows:
            report_data.set_table(table, rows)
            if table == main:
                for direction, target in split.items():
                    if isolate:
                        report_data.set_table(target, [r for r in rows if r.get("drug_type") == direction])
                    else:
                        for item in report_data.get_table(target):
                            item.pop("_kb_rows", None)

    result = {
        "enabled": isolate, "action": action, "scope": "part3_structured_fields",
        "matched_field_count": len(hits), "issue_count": len({h["issue_id"] for h in hits}),
        "suppressed_field_count": len(hits) if isolate else 0,
        "suppressed_row_count": len({(h["table"], h["row_index"]) for h in hits}) if isolate else 0,
        "rows": hits,
    }
    report_data.set_field("part3_knowledge_review", result)
    if isolate:
        report_data.set_field("part3_cross_cancer_suppression", {**result, "notice": notice})
    return result
