#!/usr/bin/env python3
# 步骤: 汇总四个评审项目的 Linux 工程回执
# 上游: validate_lung_small_panel_drafts.py 生成的 12 个隔离目录和原始、派生输入
# 输出: 仅含工程别名、校验摘要、页数和审核状态的 JSON，不修改发布清单
# 种子: 无
"""Check the private draft matrix on its producing host before publishing evidence."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path.cwd() if __file__ == "<stdin>" else Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.attest_historical_golden_manifest import (  # noqa: E402
    _candidate_renderer_from_qa, _current_clean_revision,
)
from scripts.check_production_panel_scope import draft_producer_fingerprint  # noqa: E402
from scripts.validate_lung_small_panel_drafts import (  # noqa: E402
    digest, load_panel_package, review_warnings_only,
)

PANELS = ("lung_13", "lung_62", "lung_62_pdl1", "lung_588")


def verify_case(args, revision, panel, case, template_sha):
    alias = f"CASE-LUNG-{case}"
    folder = args.draft_dir / panel / alias
    stem = f"{alias}-{panel}-draft"
    receipt = folder / "receipt.json"
    report = folder / f"{stem}.docx"
    qa_path = folder / f"{stem}.qa.json"
    r = json.loads(receipt.read_text())
    qa = json.loads(qa_path.read_text())
    generated = json.loads((folder / "generation.json").read_text())

    def require(ok, reason):
        if not ok:
            raise ValueError(f"{panel}/{case}: {reason}")

    family = panel.removesuffix("_pdl1")
    source = (args.raw_dir / f"{alias}.xlsx" if panel == "lung_588" else
              args.derived_dir / f"{alias}-derived-{family}.xlsx")
    require(r["status"] == "PASS" and r["failures"] == [] and r["generation_success"] is True
            and r["production_eligible"] is False, "unsuccessful or wrong scope")
    require(r["case"] == alias and r["panel_id"] == r["detection"]["resolved_type"] ==
            qa["project_type"] == panel, "identity mismatch")
    require(digest(source) == r["input_sha256"] and r["template_sha256"] == template_sha,
            "input or template mismatch")
    require(r["hard_literal_count"] == 0 and not r["parity_differences"]
            and not r["word_scope"]["failures"]
            and len(r["word_variant_genes"]) == len(r["expected_variants"]), "content mismatch")
    require(qa["build_provenance"]["source_revision"] == revision and
            qa["build_provenance"]["source_dirty"] is False, "stale revision")
    require(qa["metrics"]["output_sha256"] == digest(report)
            and qa["generation_id"] == generated["generation_id"] and qa == generated["qa_report"],
            "Word or QA does not match generation")
    require(qa["status"] == r["qa_status"] and (
        (qa["status"] == "PASS" and not qa["issues"]) or
        (r.get("manual_review_required") is True and review_warnings_only(
            generated, panel, no_ihc_source=r["pdl1_source"]["status"] == "not_provided"))
    ), "unresolved QA issue")
    renderer = _candidate_renderer_from_qa(qa)
    visual = qa["checks"]["visual_render"]
    pages = [Path(path).resolve() for path in visual["rendered_pages"]]
    blank = r["blank_page_gate"]
    require(r["page_count"] == len(set(pages)) == len(pages) ==
            visual["pixel_check"]["checked_pages"] == blank["page_count"] == len(blank["pages"])
            and pages and all(p.is_relative_to(folder.resolve()) and p.is_file() for p in pages),
            "incomplete rendering")
    require(visual["pixel_check"]["status"] == blank["status"] ==
            qa["checks"]["part3_cross_cancer_residuals"]["status"] == "PASS"
            and not blank["mid_document_blank_pages"], "visual or isolation gate failed")
    return {
        "case": case, "receipt_sha256": digest(receipt), "qa_sha256": digest(qa_path),
        "docx_sha256": digest(report), "pages": len(pages), "qa_status": qa["status"],
        "review_codes": sorted(i["code"] for i in qa["issues"]),
        "ihc_input": r["pdl1_source"]["status"],
        "renderer": renderer["version"], "engineering_status": r["status"],
        "blank_page_gate": blank["status"], "linux_visual_qa": visual["status"],
    }


def collect(args):
    revision = _current_clean_revision()
    panels = {}
    for panel in PANELS:
        template = load_panel_package(panel, project_root=ROOT).resolve_template_file()
        panels[panel] = {
            "producer_sha256": draft_producer_fingerprint(ROOT, panel),
            "template_sha256": digest(template),
            "cases": [verify_case(args, revision, panel, case, digest(template)) for case in "ABC"],
        }
    return {"source_revision": revision, "scope": "report_group_review_only",
            "clinical_promotion": False, "panels": panels}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for label in ("draft-dir", "raw-dir", "derived-dir", "output"):
        parser.add_argument("--" + label, type=Path, required=True)
    args = parser.parse_args()
    evidence = collect(args)
    with args.output.open("x", encoding="utf-8") as handle:
        json.dump(evidence, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print("Verified 12 Linux review drafts", evidence["source_revision"], digest(args.output))
