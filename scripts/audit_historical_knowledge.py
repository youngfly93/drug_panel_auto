#!/usr/bin/env python3
"""Inventory historical workbook risks and prioritize sources used by current QA.

The shared workbook inventory is an upper bound before panel-specific
overrides. Only exact source IDs from current-version QA can promote a
candidate to an observed field. No patient data or narrative text is exported.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from collections import Counter
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reportgen.core.case_result import file_digest, version_hashes  # noqa: E402
from reportgen.knowledge.gene_knowledge import GeneKnowledgeProvider  # noqa: E402
from reportgen.knowledge.history import matched_terms  # noqa: E402
from reportgen.panels.loader import load_panel_package  # noqa: E402
from reportgen.rules.part3 import _restricted_citations, resolve_part3_policy  # noqa: E402


def panel_scopes(root, exempt):
    scopes = {}
    for path in sorted((root / "panels").glob("*/panel.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        panel = raw["panel_id"]
        policy = resolve_part3_policy(raw.get("part3_knowledge"))
        scan = policy.get("cross_cancer_residual_scan") or {}
        shared = (raw.get("enhancer") or "").endswith(":CRC358Enhancer")
        if not policy.get("enabled", True):
            scopes[panel] = {"mode": "disabled"}
        elif not scan.get("enabled"):
            if shared and panel not in exempt:
                raise ValueError(f"{panel} 使用共享解析，但缺少历史知识适用范围检查")
            scopes[panel] = {"mode": "colorectal" if panel in exempt else "independent"}
        else:
            rule_path = path.parent / raw["rules"]["panel_rules"]
            rules = yaml.safe_load(rule_path.read_text(encoding="utf-8"))
            genes = {str(g).strip().upper() for g in rules.get("important_genes") or []}
            genes.update(str(g["name"]).strip().upper() for g in rules.get("panel_display_genes") or [])
            scopes[panel] = {"mode": scan["runtime_action"], "terms": scan["terms"],
                             "genes": genes, "colorectal": panel in exempt}
    return scopes


def inventory(root=ROOT):
    settings = yaml.safe_load((root / "config/settings.yaml").read_text(encoding="utf-8"))
    db = settings["knowledge_bases"]["gene_knowledge_db"]
    scopes = panel_scopes(root, db["colorectal_column_panels"])
    provider = GeneKnowledgeProvider({"enabled": True, "trace_history": True,
                                      "gene_knowledge_db": db})
    provider.load(str(root))
    if not provider.history or not provider._crc_column_sources or not provider._drug_full_cache:
        raise ValueError("共享工作簿缺少可读取的肠癌专属列或用药解析，请检查来源和表头")
    candidates = {}
    lookup = provider.build_reference_lookup()
    for (gene, role), entries in provider.history.entries.items():
        for value, source in entries:
            applicable = []
            terms = set()
            citations = set()
            for panel, scope in scopes.items():
                if "terms" not in scope or (scope["genes"] and gene not in scope["genes"]):
                    continue
                hits = matched_terms(value, scope["terms"])
                titles = _restricted_citations(value, lookup, scope["terms"])
                citations.update(titles)
                for matches in titles.values():
                    hits.extend(matches)
                if hits or (source["scope"] == "colorectal" and not scope["colorectal"]):
                    applicable.append(panel)
                    terms.update(hits)
            if applicable:
                candidates[source["source_id"]] = {
                    **source, "gene": gene, "field": role, "terms": sorted(terms),
                    "restricted_citations": sorted(citations),
                    "candidate_panels": applicable, "observed_reports": 0, "observed_fields": 0,
                    "observed_panels": [], "rendered_links": 0,
                }
    return {
        "workbook_sha256": file_digest(root / db["path"]),
        "panels": {panel: item["mode"] for panel, item in scopes.items()},
        "candidates": candidates,
    }


def prioritize(data, folders, root=ROOT):
    versions = {}
    seen = set()
    counts = Counter()
    for folder in folders:
        files = sorted(folder.rglob("*.qa.json"))
        if not files:
            raise ValueError("指定目录未发现 QA 文件")
        for path in files:
            qa = json.loads(path.read_text(encoding="utf-8"))
            receipt = qa.get("case_result") or {}
            panel = receipt.get("project_type")
            if panel not in data["panels"] or not receipt.get("id"):
                raise ValueError("存在未绑定项目和结果版本的 QA 文件")
            if panel not in versions:
                package = load_panel_package(panel, project_root=root)
                versions[panel] = version_hashes(root / "config", package)
            if any(receipt.get(k) != v for k, v in versions[panel].items()):
                raise ValueError(f"{panel} 的规则或工作簿已变化，请重新生成 QA")
            if receipt["id"] in seen:
                continue
            seen.add(receipt["id"])
            counts["reports"] += 1
            checks = qa["checks"]
            review = checks.get("part3_knowledge_review") or {}
            if not review and data["panels"][panel] in {"warn_only", "suppress_unsafe_fields"}:
                raise ValueError(f"{panel} 缺少历史知识来源清单，请重新生成 QA")
            linked = set()
            for hit in review.get("rows", []):
                key = hit["issue_id"]
                item = data["candidates"].get(key)
                if not item or panel not in item["candidate_panels"]:
                    counts["outside_inventory"] += 1
                    continue
                linked.add(key)
                item["observed_fields"] += 1
                if panel not in item["observed_panels"]:
                    item["observed_panels"].append(panel)
            for key in linked:
                data["candidates"][key]["observed_reports"] += 1
            rendered = checks.get("part3_cross_cancer_residuals") or {}
            if review and not rendered.get("scope_found"):
                raise ValueError(f"{panel} 无法定位病例章节，请先核对模板")
            for location in rendered.get("locations") or []:
                counts["paragraphs"] += 1
                keys = {c["issue_id"] for c in location["candidates"]} & linked
                if not keys:
                    counts["unlinked_paragraphs"] += 1
                for key in keys:
                    data["candidates"][key]["rendered_links"] += 1
    data["qa"] = dict(counts)


def export(data, output):
    output.mkdir(parents=True, exist_ok=True)
    items = sorted(data["candidates"].values(), key=lambda it: (
        -it["observed_reports"], -len(it["candidate_panels"]), it["gene"], it["location"],
    ))
    data["observed_sources"] = sum(bool(it["observed_reports"]) for it in items)
    (output / "inventory.json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8"
    )
    labels = {"intro": "基因简介", "mutation_analysis": "变异解析",
              "fixed_domain_text": "结构域", "relation": "药物关联", "clinical": "临床解析"}
    for filename, rows in [("workbook.tsv", items),
                           ("observed.tsv", [it for it in items if it["observed_reports"]])]:
        with (output / filename).open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle, delimiter="\t")
            writer.writerow(["基因", "字段", "工作簿坐标", "适用范围或命中词", "生成记录数",
                             "结构化字段数", "关联段落数（含候选）", "实测项目",
                             "潜在项目数（覆盖前）", "条目标识"])
            for item in rows:
                writer.writerow([
                    item["gene"], labels[item["field"]], item["location"],
                    "肠癌专属列" if item["scope"] else "、".join(item["terms"]),
                    item["observed_reports"], item["observed_fields"], item["rendered_links"],
                    "、".join(sorted(item["observed_panels"])),
                    len(item["candidate_panels"]), item["source_id"],
                ])


def new_pairs(data, baseline):
    previous = baseline["candidates"]
    return [
        [key, panel] for key, row in data["candidates"].items()
        for panel in row["candidate_panels"]
        if panel not in previous.get(key, {}).get("candidate_panels", [])
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--qa-dir", type=Path, action="append", default=[])
    parser.add_argument("--baseline", type=Path, help="Fail if new source/panel pairs appear")
    args = parser.parse_args()
    data = inventory()
    prioritize(data, args.qa_dir)
    if args.baseline:
        previous = json.loads(args.baseline.read_text(encoding="utf-8"))
        data["new_pairs"] = new_pairs(data, previous)
    export(data, args.output_dir)
    print(json.dumps({"candidate_sources": len(data["candidates"]),
                      "observed_sources": data["observed_sources"],
                      "modes": Counter(data["panels"].values()), "qa": data["qa"],
                      "new_pairs": len(data.get("new_pairs", []))}))
    return int(bool(data.get("new_pairs") or data["qa"].get("outside_inventory")
                    or data["qa"].get("unlinked_paragraphs")))


if __name__ == "__main__":
    raise SystemExit(main())
