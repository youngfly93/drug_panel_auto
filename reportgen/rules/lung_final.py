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
    # 第三部分基因解析与 2.1 表同序：有 A 级药物的基因排在前面（报告组 12-09 修改版终稿）。
    # 同一基因可同时有 A 级与非 A 级位点。按位点排序，避免整组被误提前。
    a_sites = {_row_variant_identity(row) for row in rows if _priority(row) == 0}
    if a_sites:
        # 旧模板的基因简介可能只有基因名。仅在该基因没有低优先级位点时提前。
        all_top = {site[0] for site in a_sites} - {
            _row_variant_identity(row)[0] for row in rows if _priority(row) != 0
        }

        def has_top_site(row):
            gene, c, p = _row_variant_identity(row)
            if not c and not p and not row.get("merged_variants"):
                return gene in all_top
            members = [row, *(row.get("merged_variants") or [])]
            return any(
                _row_variant_identity({"gene": row.get("gene"), **member}) in a_sites
                for member in members
            )

        for table in ("gene_knowledge_sections", "drug_analysis_sections", *_DRUG_TABLES.values()):
            if data.get_table(table):
                data.set_table(table, sorted(data.get_table(table), key=lambda row: not has_top_site(row)))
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


# 可由“肺癌”细化展示的明确病理亚型（送样表/原始资料须一致）。
_LUNG_SUBTYPES = frozenset({
    "肺腺癌", "肺鳞癌", "肺鳞状细胞癌", "肺腺鳞癌", "肺大细胞癌", "肺小细胞癌",
    "小细胞肺癌", "非小细胞肺癌", "肺浸润性腺癌", "肺浸润性黏液腺癌", "肺黏液腺癌",
    "肺肉瘤样癌", "肺大细胞神经内分泌癌",
})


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
    # 报告组 12-09 修改版：临床信息只写“肺癌”、各来源一致写明明确的肺癌病理亚型时，
    # 以该亚型展示。转移、待排、其他癌种等描述不细化，仍进入复核。
    refined = next(iter(sources)) if len(sources) == 1 else ""
    if re.sub(r"\s+", "", clinical) == "肺癌" and refined in _LUNG_SUBTYPES:
        status = "refined"
        data.set_field("clinical_diagnosis_display", refined)
    else:
        refined = ""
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
        **({"display": refined} if refined else {}),
        **({"ngs": originals} if originals else {}),
    })
    if status == "refined":
        return
    if status != "consistent":
        source = "原始资料" if originals else "送样表"
        data.set_field("clinical_diagnosis_display", (
            f"{clinical}（与{source}不一致，待复核）" if clinical else f"未填写（请核对{source}）"
        ))


def _dash(value) -> str:
    return str(value or "").strip() or "-"


def _ct1000_default_label(drug: str) -> str:
    match = re.match(r"^(.*?)[（(](.*?)[）)]?\s*$", drug)
    # 报告组终稿药名单元格为“英文名”换行“中文名”。
    return f"{match.group(2).strip()}\n{match.group(1).strip()}" if match else drug


def apply_ct1000_detail(data: ReportData, summaries: list, rules: dict) -> None:
    """终稿 4.3：按 Ct1000 原行出化疗药物表，并按药块标记写“结果解析”。"""
    labels = {
        tuple(_dash(r[name]) for name in ("drug", "annotation", "rs", "gene")): r["label"]
        for r in rules.get("row_labels") or []
    }
    level_labels = rules.get("level_labels") or {}
    if rules.get("irinotecan_drug_display"):
        for row in data.get_table("irinotecan_safety_rows") or []:
            row["drug"] = rules["irinotecan_drug_display"]
    for table in rules.get("tables") or []:
        collection = table["collection"]
        blocks = [
            item for item in summaries or []
            if isinstance(item, dict) and item.get("source_drug") in table["source_drugs"]
        ]
        data.set_field(f"{collection}_analysis", "")
        if not blocks:
            if not data.has_table(collection):
                data.set_table(collection, [])
            continue
        rows, seen, previous = [], set(), None
        for block in blocks:
            for row in block.get("rows") or []:
                # 读表时“-”会被当作空值；终稿空位一律显示“-”。
                key = tuple(_dash(row.get(name)) for name in (
                    "drug", "annotation", "rs", "gene", "level", "genotype", "result"))
                if key in seen:
                    continue
                seen.add(key)
                label = labels.get(key[:4]) or _ct1000_default_label(key[0])
                rows.append({
                    "DrugDisplay": "" if label == previous else label,
                    "DrugMerge": "continue" if label == previous else "restart",
                    "Gene": key[3], "Locus": key[2], "Level": key[4],
                    "Genotype": key[5], "Result": key[6],
                })
                previous = label
        data.set_table(collection, rows)
        parts = []
        for code_key, prefix in (("efficacy_code", "药物敏感性可能"), ("toxicity_code", "毒副作用风险可能")):
            values = []
            for block in blocks:
                value = level_labels.get(str(block.get(code_key) or ""))
                if value and value not in values:
                    values.append(value)
            if values:
                parts.append(prefix + "/".join(values))
        if parts:
            data.set_field(
                f"{collection}_analysis",
                f"{table['intro']}提示您在接受{table['title']}化合物治疗时，{'，'.join(parts)}。",
            )


_DRUG_TABLES = {key: f"drug_{key}_sections" for key in ("benefit", "caution", "research")}


def _norm(value) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def _locus(gene, transcript, c_hgvs, p_hgvs) -> tuple:
    return tuple(_norm(x) for x in (gene, transcript, c_hgvs, p_hgvs))


def _same_site(a: tuple, b: tuple) -> bool:
    """同基因、同转录本，p. 对上即可；没有 p. 时看 c.（报告组 2026-12-24）。"""
    if not (a[0] and a[0] == b[0] and a[1] and a[1] == b[1]):
        return False
    if a[3] and b[3]:
        return a[3] == b[3] or bool(a[2] and a[2] == b[2])
    return bool(a[2] and a[2] == b[2])


def _find_site(entries: dict, key: tuple):
    """entries 以 _locus 为键；先找 p. 一致的，再找 c. 一致的。"""
    if key in entries:
        return entries[key]
    by_p = [v for k, v in entries.items() if key[3] and k[3] == key[3] and _same_site(k, key)]
    if by_p:
        return by_p[0]
    by_c = [v for k, v in entries.items() if _same_site(k, key)]
    return by_c[0] if by_c else None


def _same_sites(a: frozenset, b: frozenset) -> bool:
    return len(a) == len(b) and all(any(_same_site(x, y) for y in b) for x in a) and all(
        any(_same_site(y, x) for x in a) for y in b
    )


def _drug_items(text) -> list[str]:
    items = re.split(r"[、\n]", str(text or ""))
    # 第二部分写“药名（A）”，第三部分药物名行写“药名（English）”；只比较中文主名。
    return [re.sub(r"（[^（）]*）", "", x).strip() for x in items if x.strip() not in ("", "--")]


def report_group_paragraphs(rules: dict) -> list[str]:
    """报告组终稿原文段落：跨癌种词表扫描只对这些逐字段落豁免。"""
    texts = list((rules.get("gene_intros") or {}).values())
    texts += [x["paragraph"] for x in (rules.get("gene_lung_paragraphs") or {}).values()]
    for row in rules.get("variant_analyses") or []:
        texts += row["paragraphs"]
    for block in rules.get("drug_blocks") or []:
        for item in block["items"]:
            texts += item["relation"] + item["clinical"]
    return list(dict.fromkeys(x.strip() for x in texts if x.strip()))


def apply_report_group_part3(data: ReportData, rules: dict) -> dict:
    """第三部分报告组原文层（两份终稿逐字转录）。

    基因简介按基因替换；TP53 肺癌段落仅替换以相同结论句结尾的历史跨癌种段落；
    变异解析和用药块只对同一位点生效（同转录本，p. 一致优先，没有 p. 时看 c.），
    用药块还要求同组位点一致且药物名行与本例第二部分一致。其他情况保持原内容
    （含占位与隔离提示）。
    """
    applied = {"intros": 0, "analyses": 0, "lung_paragraphs": 0, "drug_items": 0, "inserted_blocks": 0}
    sections = [dict(row) for row in data.get_table("gene_knowledge_sections") or []]
    variants = data.get_table("variants") or []
    transcripts = {
        (_norm(r.get("gene")), _norm(r.get("cHGVS") or r.get("c_hgvs")), _norm(r.get("pHGVS") or r.get("p_hgvs"))):
        r.get("transcript") for r in [*variants, *sections] if r.get("transcript")
    }

    def locus(gene, c_hgvs, p_hgvs):
        return _locus(gene, transcripts.get((_norm(gene), _norm(c_hgvs), _norm(p_hgvs))), c_hgvs, p_hgvs)

    intros = rules.get("gene_intros") or {}
    lung = rules.get("gene_lung_paragraphs") or {}
    analyses = {
        _locus(r["gene"], r["transcript"], r["c_hgvs"], r["p_hgvs"]): r["paragraphs"]
        for r in rules.get("variant_analyses") or []
    }
    for row in sections:
        gene = str(row.get("gene") or "").strip().upper()
        if intros.get(gene):
            row["intro"] = intros[gene]
            applied["intros"] += 1
        paragraphs = _find_site(analyses, locus(gene, row.get("c_hgvs"), row.get("p_hgvs")))
        if paragraphs:
            row["mutation_analysis"] = row["mutation_narrative"] = "\n".join(paragraphs)
            row["fixed_domain_text"] = ""
            row.pop("_legacy_cancer_source", None)
            applied["analyses"] += 1
            continue
        entry = lung.get(gene)
        narrative = [x for x in str(row.get("mutation_narrative") or "").split("\n") if x.strip()]
        if entry and row.get("_legacy_cancer_source") and narrative and narrative[-1].strip().endswith(entry["conclusion"]):
            old = narrative[-1]
            row["mutation_narrative"] = "\n".join([*narrative[:-1], entry["paragraph"]])
            row["mutation_analysis"] = str(row.get("mutation_analysis") or "").replace(old, entry["paragraph"])
            row.pop("_legacy_cancer_source", None)
            applied["lung_paragraphs"] += 1
    if sections:
        data.set_table("gene_knowledge_sections", sections)

    main = data.get_table("drug_analysis_sections") or []
    rows = [dict(r) for r in (main or [r for t in _DRUG_TABLES.values() for r in data.get_table(t) or []])]
    part2 = {locus(r.get("gene"), r.get("cHGVS"), r.get("pHGVS")): r for r in variants}

    def row_loci(row):
        members = [row, *(row.get("merged_variants") or [])]
        return frozenset(locus(row.get("gene"), m.get("c_hgvs"), m.get("p_hgvs")) for m in members)

    for block in rules.get("drug_blocks") or []:
        loci = frozenset(_locus(v["gene"], v["transcript"], v["c_hgvs"], v["p_hgvs"]) for v in block["variants"])
        items = {_norm(item["drug_name"]): item for item in block["items"]}
        matched = [r for r in rows if r.get("drug_type", "benefit") == "benefit" and _same_sites(row_loci(r), loci)]
        # 桥接层给无知识库药物块的位点插的“待报告组审”占位块，可由报告组原文取代。
        placeholders = [r for r in matched if "【待报告组审】" in str(r.get("drug_name") or "")]
        matched = [r for r in matched if r not in placeholders]
        for row in matched:
            item = items.get(_norm(row.get("drug_name")))
            if item:
                row.update(header=block["header"], relation="\n".join(item["relation"]),
                           clinical="\n".join(item["clinical"]))
                applied["drug_items"] += 1
        if matched or len(loci) != 1:
            continue
        (key,) = loci
        source = _find_site(part2, key)
        offered = set(_drug_items(source.get("benefit_drugs"))) if source else set()
        listed = [_drug_items(item["drug_name"]) for item in block["items"]]
        if not offered or not all(names and set(names) <= offered for names in listed):
            continue
        first = block["variants"][0]
        rows = [r for r in rows if not any(r is p for p in placeholders)]
        for item in block["items"]:
            rows.append({
                "gene": first["gene"], "c_hgvs": source.get("cHGVS"), "p_hgvs": source.get("pHGVS"),
                "variant": f"{source.get('cHGVS')}，{source.get('pHGVS')}",
                "drug_type": "benefit", "drug_type_cn": "潜在获益药物", "header": block["header"],
                "drug_name": item["drug_name"], "relation": "\n".join(item["relation"]),
                "clinical": "\n".join(item["clinical"]),
            })
        applied["inserted_blocks"] += 1
    if rows:
        order = {_norm(s.get("gene")): i for i, s in reversed(list(enumerate(sections)))}
        rows.sort(key=lambda r: order.get(_norm(r.get("gene")), len(order)))
        if main:
            data.set_table("drug_analysis_sections", rows)
        for direction, table in _DRUG_TABLES.items():
            data.set_table(table, [r for r in rows if r.get("drug_type", "benefit") == direction])

    lookup = data.get_field("reference_lookup")
    if isinstance(lookup, dict):
        pmids = lookup.setdefault("pmid", {})
        for ref in rules.get("references") or []:
            found = re.match(r"PMID\s*[:：]?\s*0*(\d+)", str(ref))
            if found:
                # 终稿参考文献原文（只写标题）优先于知识库条目（带期刊、年份）。
                pmids[found.group(1)] = str(ref)
    data.set_field("part3_report_group_paragraphs", report_group_paragraphs(rules))
    data.set_field("part3_report_group_applied", applied)
    return applied


def _excel_frequency_display(data: ReportData) -> None:
    """报告组终稿按 Excel 原值显示丰度（0.7%），不补两位小数的尾零（0.70%）。"""
    trim = re.compile(r"(\d+\.\d)0(?=%|$)")
    for row in data.get_table("variants_2_1") or []:
        if isinstance(row.get("af_pct"), str):
            row["af_pct"] = trim.sub(r"\1", row["af_pct"])
    sections = data.get_table("gene_knowledge_sections") or []
    for row in sections:
        if isinstance(row.get("header"), str):
            row["header"] = re.sub(r"(；\d+\.\d)0%$", r"\1%", row["header"])
        if isinstance(row.get("mutation_desc"), str):
            row["mutation_desc"] = re.sub(r"(丰度为\d+\.\d)0%", r"\1%", row["mutation_desc"])


def load_report_group_part3(panel_package) -> dict:
    if getattr(panel_package, "panel_id", None) != "lung_588_pdl1":
        return {}
    rules = load_rule_yaml(panel_package.resolve_rule_file("report_group_part3"))
    if rules.get("panel_id") != panel_package.panel_id:
        raise ValueError("第三部分报告组原文与项目不一致")
    return dict(rules)


def apply_lung_final_layout(
    data: ReportData, *, base_path: str, panel_package=None, ct1000_summaries=None,
) -> None:
    rules = {}
    contract = {}
    pdl1_display: dict = {}
    if getattr(panel_package, "panel_id", None) == "lung_588_pdl1":
        rules = dict(load_rule_yaml(panel_package.resolve_rule_file("drugs")))
        if rules.get("panel_id") != panel_package.panel_id:
            raise ValueError("药物来源与项目不一致")
        raw = load_rule_yaml(panel_package.resolve_rule_file("clinical_context"))
        if raw.get("panel_id") != panel_package.panel_id:
            raise ValueError("临床条件与项目不一致")
        contract = raw["clinical_context_contract"]
        pdl1_raw = load_rule_yaml(panel_package.resolve_rule_file("pdl1_product_contract"))
        if pdl1_raw.get("panel_id") != panel_package.panel_id:
            raise ValueError("PD-L1 合同与项目不一致")
        pdl1_display = dict(pdl1_raw.get("final_template_display") or {})
        governance = pdl1_raw.get("governance") or {}
        if not (
            governance.get("treatment_inference_allowed") is True
            and governance.get("promotion_blocked") is False
            and data.get_field("pdl1_assay_reviewed") is True
        ):
            pdl1_display.pop("match_hint", None)
        chemo = load_rule_yaml(panel_package.resolve_rule_file("chemotherapy_detail"))
        if chemo.get("panel_id") != panel_package.panel_id:
            raise ValueError("化疗明细与项目不一致")
        apply_ct1000_detail(data, ct1000_summaries or [], chemo)
    _add_summary_rows(
        data, base_path=base_path,
        brand_display=rules.get("drug_rules", {}).get("brand_display", {}),
    )
    _check_diagnosis(data)
    _attach_review_sources(data, rules, contract)
    _excel_frequency_display(data)
    # 报告组终稿参考文献按正文首次引用顺序排列，统一写作“PMID: 编号”。
    data.set_field("reference_section_display", {
        "order": "appearance", "pmid_prefix": "PMID: ", "include_trial_tables": True,
    })
    # 3.1 TMB 句子：两份终稿均写“3.2mutations/Mb”（小结表仍带空格，不动）。
    sentence = str(data.get_field("tmb_detail_sentence") or "")
    data.set_field("tmb_detail_sentence", re.sub(r"(?<=\d) mutations/Mb", "mutations/Mb", sentence))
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
    _apply_pdl1_final_display(data, pdl1_display)


def _apply_pdl1_final_display(data: ReportData, display: dict) -> None:
    """报告组 12-09 第 23 条。固定文字、原值转录、个体匹配度提示分开控制。"""
    from reportgen.core.report_generator import (
        pdl1_match_analysis,
        pdl1_transcription_analysis,
    )

    if display.get("show_fixed_grading_paragraph") is True:
        # 终版模板的段落开关，只控制固定文字是否展示；
        # 检测方案是否审定看 pdl1_assay_reviewed（QA、个体推断用），这里不改。
        data.set_field("pdl1_use_reviewed_grading", True)
    result = str(data.get_field("pdl1_result") or "").strip()
    if not result or result in {"未提供", "待补充"}:
        return
    data.set_field("pdl1_match_hint_basis", None)
    hint = display.get("match_hint") or {}
    record = data.get_field("ihc_record") or {}
    clone = re.sub(r"\s+", "", str(record.get("clone") or "")).upper()
    allowed = {re.sub(r"\s+", "", str(x)).upper() for x in hint.get("allowed_clones") or []}
    if (
        record.get("source") == hint.get("source")
        and "pdl1_result" in (record.get("fields") or [])
        and clone in allowed
    ):
        data.set_field("pdl1_match_hint_basis", {
            "clone": record.get("clone"), "sheet": record.get("sheet"),
            "row": record.get("row"), "result": result,
        })
        data.set_field("pdl1_comprehensive_analysis", pdl1_match_analysis(result))
    else:
        data.set_field("pdl1_comprehensive_analysis", pdl1_transcription_analysis(result))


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
    separator = revision.get("result_hgvs_separator")
    if separator not in (None, ",", "，"):
        raise ValueError("固定参考表检测结果分隔符只能是半角或全角逗号")
    for row in indexed.values():
        if row.get("result_mode") == "fusion":
            row["require_fusion_source"] = True
        if separator:
            row["result_hgvs_separator"] = separator
    return list(indexed.values())
