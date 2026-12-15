"""Request-local result shared by the preview, Word, provenance and QA stages."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from reportgen.models.report_data import ReportData


def file_digest(path: Path) -> str | None:
    if not path.is_file():
        return None
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def _normalize(value):
    if isinstance(value, dict):
        return {str(k): _normalize(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize(item) for item in value]
    if isinstance(value, (set, frozenset)):
        return sorted(map(str, value))
    return value


def fingerprint(value: Any) -> str:
    normalized = json.dumps(
        _normalize(value),
        sort_keys=True,
        default=str,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(normalized.encode()).hexdigest()


def version_hashes(config_dir: str, package) -> dict:
    """Hash rule contents, including overlays and the shared knowledge resources."""
    config = Path(config_dir)
    knowledge = config.parent / "data" / "knowledge_bases" / "processed"
    rules = {
        name: file_digest(config / name)
        for name in (
            "mapping.yaml",
            "settings.yaml",
            "drug_brands.yaml",
            "filtering.yaml",
            "cnv_fusion_hla_mapping.yaml",
            "drug_tables_config.yaml",
            "signatures.yaml",
        )
    }
    if package:
        rules["panel.yaml"] = file_digest(package.root_dir / "panel.yaml")
        for name in (*package.rules.values(), *package.mappings.values()):
            rules[name] = file_digest(package.root_dir / name)
        if "guideline_tables" in package.rules:
            path = package.resolve_rule_file("guideline_tables")
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            source = str(raw.get("source_panel_id") or "")
            if re.fullmatch(r"[a-z][a-z0-9_]*", source):
                rules["inherited_guideline"] = file_digest(
                    package.root_dir.parent / source / "rules" / "guideline_tables.yaml"
                )
        for name in (
            package.raw.get("reviewed_part3_overlay"),
            *(package.raw.get("reviewed_part3_overlay_additions") or []),
        ):
            if isinstance(name, str) and name:
                rules[name] = file_digest(package._resolve_path(name))
    files = {
        str(p.relative_to(knowledge)): file_digest(p)
        for p in knowledge.rglob("*")
        if p.suffix.lower() in {".xlsx", ".yaml", ".tsv", ".csv", ".json"}
        and not p.name.startswith(".")
    }
    return {"rules_sha256": fingerprint(rules), "knowledge_sha256": fingerprint(files)}


def field_state(raw, *, numeric=False, enabled=True, matched=None):
    """Only an explicit source value can establish a negative result."""
    if not enabled:
        return "disabled"
    if matched is False:
        return "no_match"
    if raw is None or str(raw).strip() in {"", "--", "-", "未提供", "未检测"}:
        return "missing"
    if str(raw).strip() in {"阴性", "未检出"}:
        return "negative"
    if numeric:
        try:
            number = float(raw)
        except (ValueError, TypeError):
            return "parse_error"
        if not math.isfinite(number) or isinstance(raw, bool):
            return "parse_error"
        return "zero" if number == 0 else "present"
    return "present"


def source_states(data: ReportData) -> dict:
    states = {}
    if review := data.get_field("diagnosis_review"):
        states["clinical_diagnosis"] = {"source": "clinical_and_ihc", "state": review["state"]}
    if cnv := data.get_field("cnv_sources"):
        states["cnv"] = {"source": "Cnv", "state": cnv["state"]}
    for key in ("msi_status", "tmb_value", "pdl1_result", "pdl1_tps", "pdl1_cps"):
        source = data.metadata.get("mapped_inputs", {}).get(key)
        value = source.get("value") if source else None
        state = field_state(value, numeric=key == "tmb_value")
        origin = source["source"] if source else "none"
        if key in data.metadata.get("parse_failures", {}):
            state, origin = "parse_error", "excel"
        elif key in {"pdl1_tps", "pdl1_cps"} and state == "present":
            from reportgen.rules.pdl1 import parse_bounded_score

            numeric, comparator = parse_bounded_score(value)
            if numeric is None:
                state = "parse_error"
            elif numeric == 0 and not comparator:
                state = "zero"
        if key in (data.get_field("ihc_record") or {}).get("fields", []):
            origin = "ihc_workbook"
        states[key] = {"state": state, "source": origin}
    for module, table in (
        ("targeted_drug", "targeted_drug_tips"),
        ("immune", "immune_positive_variants"),
        ("chemotherapy", "chemotherapy"),
    ):
        status = str(data.get_field(module + "_module_status") or "")
        if module == "immune":
            matched = any(
                data.get_table(f"immune_{key}_variants")
                for key in ("positive", "negative", "hyperprogression")
            )
        else:
            matched = bool(data.get_table(table))
        states[module] = {
            "source": "panel_rules",
            "state": field_state(
                status or None,
                enabled="未启用" not in status and status != "disabled",
                matched=matched if status == "已启用" else None,
            ),
        }
    return states


@dataclass(frozen=True)
class CaseResult:
    """Never share mutable tables across consumers or expose raw inputs in the receipt."""

    _snapshot: ReportData = field(repr=False)
    _receipt: str

    @classmethod
    def freeze(cls, state, config_dir) -> CaseResult:
        snapshot = copy.deepcopy(state.report_data)
        template = state.template_identity or {}
        excel = state.excel_data
        receipt = {
            "schema_version": "1.0",
            "project_type": state.canonical_project_type,
            "panel_version": getattr(state.panel_package, "version", None),
            "template_id": template.get("template_id"),
            "template_version": template.get("version"),
            "template_sha256": template.get("sha256"),
            "input_sha256": file_digest(Path(excel.file_path)),
            "effective_input_sha256": fingerprint(
                [
                    excel.single_values,
                    excel.table_data,
                    excel.metadata.get("field_source_overrides"),
                ]
            ),
            **version_hashes(config_dir, state.panel_package),
            "result_sha256": fingerprint(snapshot.context),
            "states": source_states(snapshot),
            "counts": {
                key: snapshot.get_field(key)
                for key in (
                    "total_variants_count",
                    "drug_related_count",
                    "targeted_or_immune_related_count",
                )
            },
            "variant_sets": snapshot.metadata.get("variant_sets", {}),
        }
        # A serializer round-trip also normalizes date and decimal values.
        receipt = json.loads(json.dumps(receipt, sort_keys=True, default=str))
        receipt["id"] = fingerprint(receipt)
        return cls(snapshot, json.dumps(receipt, sort_keys=True, default=str))

    @property
    def receipt(self) -> dict:
        return json.loads(self._receipt)

    def project(self) -> ReportData:
        return copy.deepcopy(self._snapshot)
