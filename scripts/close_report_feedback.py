"""Link a local feedback sidecar to reproducible, de-identified pytest evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path


def _evidence(path: Path) -> tuple[str, dict[str, str]]:
    """Read outcomes only. Do not copy test logs or clinical data into receipts."""
    raw = path.read_bytes()
    cases = {}
    for item in ET.fromstring(raw).iter("testcase"):
        name = item.attrib["name"]
        key = f"{item.attrib['classname']}::{name}"
        if key in cases:
            raise ValueError(f"重复测试记录 {key}")
        cases[key] = next(
            (kind for kind in ("error", "skipped", "failure") if item.find(kind) is not None),
            "pass",
        )
    return hashlib.sha256(raw).hexdigest(), cases


def close_feedback(
    metadata: Path,
    before: Path,
    after: Path,
    regression: str,
    control: str,
    neighbor: str,
) -> None:
    """Require a reproduced failure, its fix, and passing control / adjacent panel cases."""
    if not metadata.name.endswith(".meta.json") or metadata.is_symlink():
        raise ValueError("仅支持反馈归档元数据文件")
    record = json.loads(metadata.read_text(encoding="utf-8"))
    context = record.get("context") or {}
    if not context.get("feedback_id") or record.get("status") not in {"new", "investigating"}:
        raise ValueError("缺少反馈编号或该反馈已关闭")
    if len({regression, control, neighbor}) != 3:
        raise ValueError("复现、对照和相邻产品需要不同的测试")
    old_hash, previous = _evidence(before)
    new_hash, current = _evidence(after)
    if previous.get(regression) != "failure":
        raise ValueError("旧版本未复现指定的断言失败")
    for key in (regression, control, neighbor):
        if current.get(key) != "pass":
            raise ValueError(f"修复后缺少通过记录 {key}")
    context["regression_case"] = {
        "regression": regression,
        "control": control,
        "neighbor": neighbor,
        "before_junit_sha256": old_hash,
        "after_junit_sha256": new_hash,
    }
    record["status"] = "resolved"
    record["resolved_at"] = datetime.now(timezone.utc).isoformat()
    with tempfile.NamedTemporaryFile(dir=metadata.parent, delete=False) as handle:
        tmp = Path(handle.name)
        handle.write(json.dumps(record, ensure_ascii=False, indent=2).encode())
    try:
        os.replace(tmp, metadata)
    finally:
        tmp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metadata", type=Path)
    for flag in ("before", "after"):
        parser.add_argument("--" + flag, type=Path, required=True)
    for flag in ("regression", "control", "neighbor"):
        parser.add_argument("--" + flag, required=True, help="JUnit classname::name")
    try:
        close_feedback(**vars(parser.parse_args()))
    except (KeyError, OSError, ValueError, ET.ParseError) as exc:
        parser.error(str(exc))
