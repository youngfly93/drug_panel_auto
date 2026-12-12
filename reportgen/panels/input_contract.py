"""Runtime validation for Panel-declared Excel table and column contracts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _case_sheet_values(excel_data: Any, fields: set[str]) -> dict[str, tuple[Any, str]]:
    """Read a single case, never choose the first of several specimens."""
    values: dict[str, tuple[Any, str]] = {}
    for sheet, prefix in (("HRD", "hrd_"), ("PD-L1", "pdl1_"), ("PDL1", "pdl1_")):
        if not any(k.startswith(prefix) for k in fields):
            continue
        rows = excel_data.table_data.get(sheet) or []
        if not rows:
            continue
        pair = next(((k, v) for k, v in (("Key", "Value"), ("字段", "值"), ("指标", "结果"))
                     if k in rows[0] and v in rows[0]), None)
        if pair:
            cells = [(str(row.get(pair[0]) or "").strip(), row.get(pair[1])) for row in rows]
        elif len(rows) == 1:
            cells = list(rows[0].items())
        else:
            raise ValueError(f"{sheet} 表含多行病例结果，请按样本拆分或使用字段/值两列。")
        for key, value in cells:
            if value is None or not str(value).strip():
                continue
            if key in {"sample_id", "样本编号", "样本条形码"}:
                expected = {str(excel_data.single_values[k]).strip()
                            for k in ("sample_id", "样本编号", "样本条形码")
                            if excel_data.single_values.get(k) not in (None, "")}
                if expected and expected != {str(value).strip()}:
                    raise ValueError(f"{sheet} 表样本编号与基本信息不一致。")
            if key in values and str(values[key][0]) != str(value):
                raise ValueError(f"{sheet} 表有同名字段的冲突结果。")
            values[key] = (value, sheet)
    return values


def map_optional_panel_fields(report_data: Any, excel_data: Any, panel_package: Any) -> None:
    """Map explicitly declared optional scalars, never infer a clinical value.

    The neutral missing marker belongs only to these declared display fields;
    a misspelled template variable still fails the strict template contract.
    """
    contract = getattr(panel_package, "input_contract", None) or {}
    fields = contract.get("optional_source_fields") or {}
    if not isinstance(fields, Mapping):
        raise ValueError("optional_source_fields must map field names to source keys")
    case_fields = set(contract.get("case_result_fields") or [])
    extra = _case_sheet_values(excel_data, case_fields) if case_fields else {}
    provenance = {}
    for field, synonyms in fields.items():
        if field in case_fields:
            candidates = []
            for key in [field, *_string_list(synonyms)]:
                if key in extra:
                    val, sheet = extra[key]
                    candidates.append((val, f"{sheet}.{key}"))
                val = excel_data.single_values.get(key)
                if val is not None and str(val).strip():
                    candidates.append((val, key))
            if len({str(value).strip() for value, _ in candidates}) > 1:
                raise ValueError(f"{field} 在输入表或表单中存在冲突，请核对原始记录。")
            value, source_key = candidates[0] if candidates else ("未提供", None)
            override = (excel_data.metadata.get("field_source_overrides") or {}).get(field) or {}
            source = "default"
            if source_key:
                source = "excel" if "." in source_key else override.get("source", "excel")
            report_data.set_field(field, value)
            provenance[field] = {"source": source, "source_key": source_key,
                                 "provided": bool(candidates), "inferred": False}
            continue
        if report_data.get_field(field) not in (None, ""):
            continue
        source_key = next(
            (
                key
                for key in [field, *_string_list(synonyms)]
                if excel_data.single_values.get(key) not in (None, "")
            ),
            None,
        )
        value = excel_data.single_values[source_key] if source_key else "未提供"
        report_data.set_field(field, value)
        override = (excel_data.metadata.get("field_source_overrides") or {}).get(field) or {}
        provenance[field] = {
            "source": (override.get("source") or "excel") if source_key else "default",
            "source_key": source_key,
            "provided": source_key is not None,
            "inferred": False,
        }
    if provenance:
        report_data.metadata["optional_source_fields"] = provenance


def _value(source: Any, name: str, default: Any) -> Any:
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _normalized(value: Any) -> str:
    return str(value or "").strip().casefold()


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item).strip() for item in value if str(item or "").strip()]


def _table_index(excel_data: Any) -> dict[str, str]:
    names: list[Any] = list(_value(excel_data, "sheet_names", []) or [])
    table_data = _value(excel_data, "table_data", {}) or {}
    if isinstance(table_data, Mapping):
        names.extend(table_data)
    metadata = _value(excel_data, "metadata", {}) or {}
    table_columns = (
        metadata.get("table_columns", {}) if isinstance(metadata, Mapping) else {}
    )
    if isinstance(table_columns, Mapping):
        names.extend(table_columns)

    result: dict[str, str] = {}
    for name in names:
        text = str(name or "").strip()
        if text:
            result.setdefault(_normalized(text), text)
    return result


def _table_rows(excel_data: Any, table_name: str) -> list[Any]:
    table_data = _value(excel_data, "table_data", {}) or {}
    if not isinstance(table_data, Mapping):
        return []
    wanted = _normalized(table_name)
    for name, rows in table_data.items():
        if _normalized(name) == wanted and isinstance(rows, list):
            return rows
    return []


def _table_columns(excel_data: Any, table_name: str) -> set[str]:
    columns: set[str] = set()
    metadata = _value(excel_data, "metadata", {}) or {}
    table_columns = (
        metadata.get("table_columns", {}) if isinstance(metadata, Mapping) else {}
    )
    if isinstance(table_columns, Mapping):
        wanted = _normalized(table_name)
        for name, values in table_columns.items():
            if _normalized(name) == wanted:
                columns.update(_normalized(value) for value in _string_list(values))

    for row in _table_rows(excel_data, table_name):
        if isinstance(row, Mapping):
            columns.update(_normalized(key) for key in row if _normalized(key))
    return columns


def validate_excel_input_contract(
    excel_data: Any,
    input_contract: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Return safe, structural failures for required sheets and columns.

    Only configured table/column names are returned. Patient values, filenames,
    and row contents are never included in the validation payload.
    """

    if not isinstance(input_contract, Mapping) or not input_contract:
        return []

    failures: list[dict[str, Any]] = []
    table_index = _table_index(excel_data)
    required_tables = _string_list(input_contract.get("required_tables"))

    for table in required_tables:
        if _normalized(table) not in table_index:
            failures.append(
                {
                    "code": "REQUIRED_TABLE_MISSING",
                    "table": table,
                    "columns": [],
                }
            )

    required_columns = input_contract.get("required_columns") or {}
    if isinstance(required_columns, Mapping):
        for table, raw_columns in required_columns.items():
            table_name = str(table or "").strip()
            if not table_name or _normalized(table_name) not in table_index:
                continue
            observed = _table_columns(excel_data, table_name)
            for column in _string_list(raw_columns):
                if _normalized(column) not in observed:
                    failures.append(
                        {
                            "code": "REQUIRED_COLUMN_MISSING",
                            "table": table_name,
                            "columns": [column],
                        }
                    )

    required_any_columns = input_contract.get("required_any_columns") or {}
    if isinstance(required_any_columns, Mapping):
        for table, raw_columns in required_any_columns.items():
            table_name = str(table or "").strip()
            columns = _string_list(raw_columns)
            if (
                not table_name
                or not columns
                or _normalized(table_name) not in table_index
            ):
                continue
            observed = _table_columns(excel_data, table_name)
            if not any(_normalized(column) in observed for column in columns):
                failures.append(
                    {
                        "code": "REQUIRED_ANY_COLUMN_MISSING",
                        "table": table_name,
                        "columns": columns,
                    }
                )

    return failures


def describe_input_contract_failure(failure: Mapping[str, Any]) -> str:
    """Format one safe structural failure for logs or API errors."""

    code = str(failure.get("code") or "")
    table = str(failure.get("table") or "").strip()
    columns = _string_list(failure.get("columns"))
    if code == "REQUIRED_TABLE_MISSING":
        return f"缺少工作表 {table}"
    if code == "REQUIRED_ANY_COLUMN_MISSING":
        return f"工作表 {table} 至少需要一列：{' / '.join(columns)}"
    if code == "REQUIRED_COLUMN_MISSING":
        return f"工作表 {table} 缺少列 {columns[0] if columns else ''}"
    return f"工作表 {table} 不满足输入契约"


def input_contract_failures_as_missing(
    failures: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Adapt structural failures to the Web preflight's missing-field shape."""

    missing: list[dict[str, str]] = []
    for index, failure in enumerate(failures, start=1):
        table = str(failure.get("table") or "").strip()
        columns = _string_list(failure.get("columns"))
        code = str(failure.get("code") or "INPUT_CONTRACT_FAILURE")
        identity = ":".join([code, table, *columns]) or f"failure:{index}"
        missing.append(
            {
                "field": identity,
                "label": describe_input_contract_failure(failure),
            }
        )
    return missing
