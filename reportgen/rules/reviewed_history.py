"""Use reviewed historical drug text without changing a panel's clinical decisions."""

from __future__ import annotations

import re
import unicodedata

from reportgen.knowledge.history import matched_terms


def _plain(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")))


def _site(row):
    return (
        _plain(row.get("gene")).upper(),
        _plain(row.get("cHGVS") or row.get("c_hgvs")),
        _plain(row.get("pHGVS") or row.get("p_hgvs")),
    )


def _drug_lines(value):
    if not isinstance(value, (list, tuple)):
        value = re.split("[\n、;；]", value or "")
    return sorted(_plain(t) for t in value if _plain(t) not in {"", "-", "--"})


def _fill_placeholder(data, row):
    """Only fill matching single-site benefit placeholders, never override a signed block."""
    if len(row["loci"]) != 1 or not row["blocks"] or _drug_lines(row["caution"]):
        return False
    site = row["loci"][0]
    target = (row["gene"], site["c"], site["p"])
    variants = [v for v in data.get_table("variants") if _site(v) == target]
    if len(variants) != 1:
        return False
    source = variants[0]
    if _plain(source.get("transcript")) != site["transcript"] or _drug_lines(
        source.get("caution_drugs_full") or source.get("caution_drugs")
    ):
        return False
    offered = _drug_lines(
        source.get("benefit_drugs_full") or source.get("benefit_drugs")
    )
    if not offered or offered != _drug_lines(row["benefit"]):
        return False
    # Preserve combination partners and evidence grades in the comparison above.
    names = {re.sub(r"\([A-D]\)$", "", drug) for drug in offered}
    for item in row["blocks"]:
        labels = [
            re.sub(r"\([a-zA-Z0-9 .,-]+\)", "", drug)
            for drug in _drug_lines(item["drug"])
        ]
        if not labels or not set(labels) <= names:
            return False
    main = data.get_table("drug_analysis_sections")
    rows = main or data.get_table("drug_benefit_sections")
    targets = [
        r
        for r in rows
        if _site(r) == target and r.get("drug_type", "benefit") == "benefit"
    ]
    if (
        len(targets) != 1
        or targets[0].get("merged_variants")
        or "【待报告组审】" not in str(targets[0].get("drug_name"))
    ):
        return False
    placeholder = targets[0]
    expanded = [
        dict(
            placeholder,
            drug_name=item["drug"],
            relation=item["relation"],
            clinical=item["clinical"],
            history_entry_id=row["id"],
        )
        for item in row["blocks"]
    ]
    index = rows.index(placeholder)
    rows[index : index + 1] = expanded
    if main:
        data.set_table(
            "drug_benefit_sections",
            [r for r in main if r.get("drug_type", "benefit") == "benefit"],
        )
    return True


def bind_history(data, panel_id, provider, *, policy, isolate, allow_word):
    # This key is owned exclusively by the server. Discard any untrusted template input.
    data.context.pop("reviewed_drug_matches", None)
    if not provider or isolate or not policy.get("enabled", True) or not panel_id:
        return
    matches = []
    terms = (policy.get("cross_cancer_residual_scan") or {}).get("terms") or []
    for row in provider(panel_id, data):
        if (
            row.get("panel_id") != panel_id
            or row.get("status") != "approved"
            or not row.get("dx_verified")
        ):
            continue
        if terms and matched_terms(str(row), terms):
            continue
        filled = allow_word and _fill_placeholder(data, row)
        matches.append({**row, "in_word": filled})
    if matches:
        data.set_table("reviewed_drug_matches", matches)
