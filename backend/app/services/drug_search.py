"""Separate reference lookup from exact matching. Never broaden a grouped variant."""

import re
import unicodedata

from reportgen.rules.lung_final import load_report_group_part3

from app.services import knowledge_service as catalog
from app.services.drug_catalog import lines
from app.services.drug_extract import GENE, TRANSCRIPT, C, P, compact
from app.services.drug_review import approved


def parse_query(text):
    items = []
    for n, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        terms = re.split(r"[\s,;:]+", unicodedata.normalize("NFKC", line).strip(" ,;:"))
        gene = terms[0].upper()
        if not re.fullmatch(GENE, gene):
            raise ValueError(f"第 {n} 行应以基因名开头")
        loc = {"gene": gene}
        for term in terms[1:]:
            field = next(
                (
                    k
                    for k, p in (("transcript", TRANSCRIPT), ("c", C), ("p", P))
                    if re.fullmatch(p, term)
                ),
                None,
            )
            if not field or field in loc:
                raise ValueError(f"第 {n} 行位点无法识别，请按基因、转录本、c.、p. 输入")
            loc[field] = term
        if loc not in items:
            items.append(loc)
    if not 1 <= len(items) <= 100:
        raise ValueError("请输入 1 至 100 个基因或位点")
    return items


def match(row, queries):
    gene = row["gene"]
    if not row["loci"]:
        return None
    complete = row.get("dx_verified", True)
    partial = False
    for site in row["loci"]:
        same = [
            q
            for q in queries
            if q["gene"] == gene
            and all((not q.get(k) or q[k] == site.get(k)) for k in ("c", "p", "transcript"))
        ]
        partial |= bool(same)
        complete &= any(q.get("c") and q.get("p") and q.get("transcript") for q in same)
    return "exact" if complete else "related" if partial else None


def project_rows(package, genes, diagnosis):
    """Current curated site-specific rules, displayed with the original review caveat."""
    context = catalog.load_targeted_drug_rule_context(package) or {}
    if not context.get("enabled"):
        return
    texts = load_report_group_part3(package)
    for rule in context.get("reviewed_variant_overrides") or []:
        gene = rule.get("gene")
        if gene not in genes or not rule.get("runtime_eligible"):
            continue
        required = rule.get("context_requirements") or {}
        if required.get("lung_histology") == ["非小细胞肺癌"] and diagnosis not in {
            "肺腺癌",
            "肺鳞癌",
            "非小细胞肺癌",
        }:
            continue
        cs = rule.get("c_hgvs")
        p = rule.get("p_hgvs")
        tr = rule.get("transcript")
        if not tr or not cs or not isinstance(p, str) or not p:
            continue
        for c in cs if isinstance(cs, list) else [cs]:

            def same(v):
                return (v["gene"], v["transcript"], v["c_hgvs"], v["p_hgvs"]) == (gene, tr, c, p)

            blocks = []
            for block in texts.get("drug_blocks", []):
                if len(block["variants"]) == 1 and same(block["variants"][0]):
                    blocks.extend(
                        dict(
                            drug=item["drug_name"],
                            relation=lines(item["relation"]),
                            clinical=lines(item["clinical"]),
                        )
                        for item in block["items"]
                    )
            yield dict(
                id=rule["rule_id"] + "-" + c,
                panel_id=package.panel_id,
                diagnosis=diagnosis,
                gene=gene,
                loci=[dict(c=c, p=p, transcript=tr)],
                benefit=lines(rule.get("benefit_drugs")),
                caution=lines(rule.get("caution_drugs")),
                status=rule["review_status"],
                source="项目规则",
                blocks=blocks,
                analysis=next(
                    (lines(a["paragraphs"]) for a in texts.get("variant_analyses", []) if same(a)),
                    "",
                ),
                notice=rule.get("_clinical_context_display_notice")
                or "请复核项目适用条件和证据等级",
            )


def search(db, panel, diagnosis, text):
    items = parse_query(text)
    genes = {q["gene"] for q in items}
    from reportgen.knowledge.history import matched_terms

    package = catalog._get_panel_package(panel)
    policy = package.raw.get("part3_knowledge") or {}
    terms = (policy.get("cross_cancer_residual_scan") or {}).get("terms") or []
    stored = approved(db, panel, diagnosis, genes) if policy.get("enabled", True) else []
    available = [row for row in stored if not matched_terms(str(row), terms)]
    available.extend(project_rows(package, genes, diagnosis))
    results = []
    for row in available:
        state = match(row, items)
        if state:
            results.append({**row, "match": state})
    results.sort(key=lambda r: (r["match"] != "exact", r["gene"]))
    missing = [n for n, q in enumerate(items, 1) if not any(match(r, [q]) for r in results)]
    return {"items": results[:100], "total": len(results), "missing": missing}


def report_matches(db, panel, data):
    dx = data.get_field("diagnosis_review") or {}
    if dx and dx.get("state") not in {"consistent", "refined"}:
        return []
    diagnosis = compact(dx.get("display") or data.get_field("clinical_diagnosis"))
    queries = []
    for v in data.get_table("variants") or []:
        queries.append(
            dict(
                gene=compact(v.get("gene")).upper(),
                transcript=compact(v.get("transcript")),
                c=compact(v.get("cHGVS") or v.get("c_hgvs")),
                p=compact(v.get("pHGVS") or v.get("p_hgvs")),
            )
        )
    if not queries or not diagnosis:
        return []
    return [
        row
        for row in approved(db, panel, diagnosis, {q["gene"] for q in queries})
        if row["dx_verified"] and match(row, queries) == "exact"
    ]


def web_drug_matches(panel_id, data):
    """Worker and preview use the same projection, without a process-local cache."""
    from pathlib import Path

    from sqlalchemy import inspect

    from app.database import SessionLocal, engine
    from app.models import DrugCandidate

    # The bridge can also be used for offline work before the Web app is initialized.
    if engine.url.get_backend_name() == "sqlite":
        name = engine.url.database
        if name and name != ":memory:" and not Path(name).exists():
            return []
    if not inspect(engine).has_table(DrugCandidate.__tablename__):
        return []
    with SessionLocal() as db:
        return report_matches(db, panel_id, data)
