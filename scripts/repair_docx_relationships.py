#!/usr/bin/env python3
# 步骤: 72 历史 Word 失效关系外科修复
# 上游: .work/lung588_historical_refs/CASE-*.reference.docx
# 输出: .work/lung588_historical_refs/repaired/*.repaired.docx、repair_manifest.json
# 种子: 无（确定性 OOXML 关系校验与节点移除）
"""Repair broken internal relationships in DOCX copies without touching sources.

The tool is deliberately conservative:

* source files are never modified;
* external relationships are ignored;
* only a ``NULL`` target, or an internal target missing from the package, is
  removed;
* XML nodes that reference a removed image relationship are removed with the
  relationship so the repaired copy does not retain an orphan ``r:embed``;
* the manifest contains aliases and hashes, never source paths or document text.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reportgen.utils.docx_relationships import repair_docx


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    records: list[dict[str, object]] = []
    for source in args.sources:
        if not source.is_file():
            raise FileNotFoundError(f"input DOCX does not exist: {source.name}")
        output = args.output_dir / f"{source.stem}.repaired.docx"
        records.append(repair_docx(source, output))

    manifest = {
        "schema_version": 1,
        "status": "PASS",
        "documents": records,
    }
    manifest_path = args.output_dir / "repair_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "status": "PASS",
                "documents": len(records),
                "removed_relationships": sum(
                    len(record["removed_relationships"]) for record in records
                ),
                "manifest": manifest_path.name,
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
