"""Public, path-free projection of the same registry used by the report worker."""
from pathlib import Path
from typing import Optional

from pydantic import BaseModel
from reportgen.core.enhancer_registry import get_panel_registry
from reportgen.panels.loader import PanelPackage
from reportgen.panels.registry import UnknownPanelError
from reportgen.panels.release_scope import (
    PanelReleaseDisabledError,
    disabled_project_types,
)

from app.config import settings


class TemplateOption(BaseModel):
    id: str
    version: str
    status: str
    label: str


class GenerationPanel(BaseModel):
    id: str
    name: str
    status: str
    default_template: Optional[str]
    templates: list[TemplateOption]
    batch_enabled: bool
    review_only: bool
    available: bool
    reason: str = ""


def review_only(project_type: Optional[str]) -> bool:
    registry = get_panel_registry()
    if not project_type or not registry.is_registered(project_type):
        return False
    package = registry.get(project_type).package
    return bool(package and (package.raw.get("release_governance") or {}).get("review_only"))


def _availability(panel_id: str, package: Optional[PanelPackage]) -> str:
    disabled = disabled_project_types(settings.disabled_project_types) | disabled_project_types()
    if panel_id in disabled:
        return "当前发布版本未开放该项目"
    if package is not None:
        governance = package.raw.get("release_governance") or {}
        if governance.get("web_enabled") is False:
            return "模板仍有待替换的病例内容，暂不开放生成"
        if package.raw.get("status") not in {"active", "pilot", "draft"}:
            return "该项目已停用"
    return ""


def _templates(package: PanelPackage) -> list[TemplateOption]:
    options = []
    names = {item["id"]: item.get("label") for item in package.raw["templates"]}
    for key, template in package.templates.items():
        if template.status not in {"active", "pilot", "draft"}:
            continue
        path = package.resolve_template_file(key)
        if path.suffix.lower() != ".docx" or not path.is_file():
            continue
        default = key == package.default_template_id
        label = names.get(key) or f"{package.display_name} v{template.version}"
        options.append(TemplateOption(
            id=key, status=template.status, version=template.version,
            label=label + ("（默认）" if default else ""),
        ))
    return sorted(options, key=lambda opt: opt.id != package.default_template_id)


def generation_catalog() -> list[GenerationPanel]:
    registry = get_panel_registry()
    result = []
    for key in registry.panel_ids():
        package = registry.get(key).package
        if package is None and key != "mlf_result":
            continue
        reason = _availability(key, package)
        options = _templates(package) if package else []
        if package and not any(t.id == package.default_template_id for t in options):
            reason = reason or "默认模板不可用"
        raw = package.raw if package else {}
        policy = raw.get("batch_generation") or {}
        result.append(GenerationPanel(
            id=key, name=package.display_name if package else "MLF基因检测结果",
            status=raw.get("status", "legacy"), review_only=review_only(key),
            templates=options if not reason else [],
            default_template=package.default_template_id if package and not reason else None,
            available=not reason, reason=reason,
            batch_enabled=not reason and policy.get("enabled", True),
        ))
    return result


def resolve_generation_template(
    project_type: Optional[str], template_name: Optional[str], template_dir: str,
) -> Path:
    """Only accept a template declared for this panel, including legacy basenames."""
    try:
        entry = get_panel_registry().get(project_type)
    except UnknownPanelError as exc:
        raise PanelReleaseDisabledError("无法识别检测项目，请重新选择。") from exc
    name = str(template_name or "").strip()
    if not entry:
        raise PanelReleaseDisabledError("未确定检测项目，请先选择项目。")
    package = entry.package
    reason = _availability(entry.panel_id, package)
    if reason:
        raise PanelReleaseDisabledError(reason)
    if package is not None:
        selected = name or package.default_template_id
        allowed = {t.id for t in _templates(package)}
        if package.default_template_id not in allowed:
            raise PanelReleaseDisabledError("默认模板不可用。")
        for key in allowed:
            path = package.resolve_template_file(key)
            if selected in {key, path.name}:
                return path
    elif entry.panel_id == "mlf_result":
        legacy = Path(template_dir) / "aligned_template_with_cnv_fusion_hla_FIXED.docx"
        if not name or name == legacy.name:
            return legacy
    raise PanelReleaseDisabledError("所选模板不属于该项目、已停用或文件缺失，请重新选择。")
