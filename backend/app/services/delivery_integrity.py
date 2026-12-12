"""Read current delivery evidence. Never use the task list's cached QA as proof."""

import hashlib
import json
import re
from pathlib import Path

from reportgen.core.case_result import file_digest, fingerprint, version_hashes
from reportgen.core.enhancer_registry import get_panel_registry

from app.config import settings
from app.services.generation_catalog import _availability

# Other warnings (including new codes) require correction or a policy decision.
ACKNOWLEDGEABLE = {"TOC_PAGE_NUMBERS_MISSING"}


def digest(path: Path) -> str:
    with path.open("rb") as handle:
        sha = hashlib.sha256()
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha.update(chunk)
        return sha.hexdigest()


def manifest_digest(value: dict) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def formal_scope(project, template_id=None):
    registry = get_panel_registry()
    if not project or not registry.is_registered(project):
        return False
    package = registry.get(project).package
    if not package or _availability(package.panel_id, package):
        return False
    policy = package.raw.get("release_governance") or {}
    template = package.templates.get(template_id or package.default_template_id)
    return bool(
        package.raw.get("status") == "active"
        and template
        and template.status == "active"
        and not policy.get("review_only")
        and policy.get("release_mode") != "report_group_pilot_draft"
    )


def current_version(project, template_id):
    package = get_panel_registry().get(project).package
    template = package.templates[template_id]
    return {
        "project_type": package.panel_id,
        "panel_version": package.version,
        "template_id": template_id,
        "template_version": template.version,
        "template_sha256": file_digest(package.resolve_template_file(template_id)),
        **version_hashes(settings.upstream_config_dir, package),
    }


def inspect_artifact(output, project, index=None, cached_status=None, versions=None):
    """Return non-identifying receipt and scoped failures for a single document."""
    scope = "task" if index is None else f"file:{index}"
    issues = []
    receipt = {"file_index": index, "project_type": project}

    def flag(code, message, level="blocker"):
        issues.append(dict(level=level, code=code, message=message, scope=scope))

    if not formal_scope(project):
        flag("DRAFT_REVIEW_ONLY", "该项目未开放正式交付，只能下载草稿。")
    path = Path(output) if output else None
    if not path or not path.is_file() or path.suffix.lower() != ".docx":
        flag("OUTPUT_MISSING", "缺少报告文件。")
        return receipt, issues
    try:
        receipt["output_sha256"] = digest(path)
    except OSError:
        flag("OUTPUT_MISSING", "无法读取报告文件。")
    qa_file = path.with_suffix(".qa.json")
    if not qa_file.is_file():
        flag("QA_MISSING", "缺少对应的 QA，请重新生成。")
        return receipt, issues
    try:
        content = qa_file.read_bytes()
        receipt["qa_sha256"] = hashlib.sha256(content).hexdigest()
        qa = json.loads(content)
        if not isinstance(qa, dict):
            raise ValueError
        status = qa.get("status")
        items = qa.get("issues")
        expected = qa.get("metrics", {}).get("output_sha256")
        if (
            status not in ("PASS", "WARN", "FAIL")
            or not isinstance(items, list)
            or not all(isinstance(item, dict) for item in items)
            or not isinstance(expected, str)
            or not re.fullmatch("[a-f0-9]{64}", expected)
        ):
            raise ValueError
        receipt["qa_status"] = status
    except (OSError, ValueError, AttributeError, TypeError):
        flag("QA_INVALID", "QA 无效或缺少成品指纹，请重新生成。")
        return receipt, issues

    if expected != receipt.get("output_sha256"):
        flag("OUTPUT_HASH_MISMATCH", "当前 Word 与 QA 检查的文件不一致，请重新生成并审核。")
    if qa.get("project_type") and qa["project_type"] != project:
        flag("QA_PROJECT_MISMATCH", "质控项目与任务项目不一致。")
    case = qa.get("case_result")
    if isinstance(case, dict):
        receipt["case_result"] = case
    if formal_scope(project):
        template = case.get("template_id") if isinstance(case, dict) else None
        if not template or not isinstance(template, str):
            flag("CASE_RECEIPT_REQUIRED", "该文件没有病例版本凭据，请重新生成后审核。")
        elif not formal_scope(project, template):
            flag("DRAFT_REVIEW_ONLY", "该模板版本未开放正式交付。")
        else:
            # Cache only within this request, never across reviews.
            versions = {} if versions is None else versions
            key = (project, template)
            try:
                if key not in versions:
                    versions[key] = current_version(project, template)
                current = versions[key]
                valid = (
                    current["template_sha256"] is not None
                    and all(case.get(k) == v for k, v in current.items())
                    and all(
                        re.fullmatch("[0-9a-f]{64}", str(case.get(k, "")))
                        for k in ("input_sha256", "effective_input_sha256", "result_sha256")
                    )
                    and case.get("id") == fingerprint({k: v for k, v in case.items() if k != "id"})
                )
            except (KeyError, OSError, ValueError):
                valid = False
            if not valid:
                flag("CASE_VERSION_STALE", "病例凭据无效或模板、规则、知识库已更新，请重新生成。")
    if cached_status and status != cached_status:
        flag("QA_STATUS_MISMATCH", "批次记录与当前 QA 状态不一致。")
    checks = qa.get("checks") or {}
    if not isinstance(checks, dict) or any(
        isinstance(result, dict) and result.get("status") == "FAIL" for result in checks.values()
    ):
        flag("QA_CHECK_FAILED", "QA 子项有失败或无效记录。")
    if status == "FAIL":
        flag("QA_FAIL", "QA 不通过。")
    if status == "WARN" and not items:
        flag("QA_WARN", "QA 有未说明的风险。")
    for item in items:
        code = str(item.get("code") or "QA_ISSUE")
        if (
            code == "PIPELINE_WARN"
            and isinstance(qa.get("pipeline"), dict)
            and qa["pipeline"].get("warning_stages") == ["QAStage"]
            and any(str(issue.get("code")) in ACKNOWLEDGEABLE for issue in items)
        ):
            # QAStage repeats the already classified layout warning.
            continue
        if item.get("level") == "info":
            continue
        acknowledged = code in ACKNOWLEDGEABLE and item.get("level") == "warning"
        flag(code, str(item.get("message") or code), "warning" if acknowledged else "blocker")
    if status == "WARN" and not any(i.get("level") in ("warning", "error") for i in items):
        flag("QA_UNCLASSIFIED", "QA 风险未分类。")
    return receipt, issues
