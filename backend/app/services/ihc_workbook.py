"""Read one source-bound PD-L1 result without retaining the multi-case workbook."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import date
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook
from reportgen.rules.pdl1 import parse_bounded_score

from app.services.file_manager import max_upload_bytes

_SCORE = r"([<>]=?|[≤≥=])?(\d+(?:\.\d+)?)%?"
_RESULT = re.compile(
    rf"TPS[:：]?{_SCORE}[,;、]CPS[:：]?{_SCORE}[,;、](阴性|阳性(?:\([低高]表达\))?)",
    re.IGNORECASE,
)
_REQUIRED = {"送检编号", "检测项目", "PDL1检测结果"}
_OPTIONAL = {"实验室编号", "抗体克隆号", "报告日期", "临床诊断"}
_RESULT_COLUMNS = {
    "pdl1_tps": ("PD-L1 TPS", "TPS", "PD-L1 TPS（%）"),
    "pdl1_cps": ("PD-L1 CPS", "CPS"),
    "pdl1_result": ("PD-L1结果", "PD-L1 Result"),
}


def _text(value):
    return unicodedata.normalize("NFKC", str(value if value is not None else "")).strip()


def _identity(value):
    return _text(value).upper().removeprefix("MLJY-")


def _label(value):
    return re.sub(r"\s+|-", "", _text(value)).upper()


def _select_record(book, case_id):
    matches = []
    found = False
    for sheet_no, sheet in enumerate(book.worksheets, 1):
        columns = {}
        for row_no, row in enumerate(sheet.iter_rows(values_only=True), 1):
            headers = [_label(v) for v in row]
            if _REQUIRED.issubset(headers):
                if any(headers.count(key) > 1 for key in _REQUIRED | _OPTIONAL):
                    raise ValueError("免疫组化表存在重复列，请核对表头。")
                columns = {
                    name: i for i, name in enumerate(headers) if name in _REQUIRED | _OPTIONAL
                }
                found = True
                continue
            if not columns:
                continue
            values = {key: row[i] if i < len(row) else None for key, i in columns.items()}
            if _identity(values["送检编号"]) != case_id or _label(values["检测项目"]) != "PDL1":
                continue
            matches.append((sheet_no, row_no, values))
    if not found:
        raise ValueError("免疫组化表需包含送检编号、检测项目、PDL1检测结果三列。")
    if len(matches) != 1:
        raise ValueError("该送检编号必须恰好匹配一条 PD-L1 记录，请核对编号和重复送检情况。")
    return matches[0]


def _score(symbol, number):
    score = ("" if symbol in (None, "=") else symbol) + number
    numeric, _ = parse_bounded_score(score)
    if numeric is None or not 0 <= numeric <= 100 or float(number) > 100:
        raise ValueError("免疫组化表中的 TPS 或 CPS 超出范围。")
    return score


def _fields(record):
    result = re.sub(r"\s+", "", _text(record["PDL1检测结果"]))
    parsed = _RESULT.fullmatch(result)
    if not parsed:
        raise ValueError("请核对送样表中的 TPS、CPS 和原始判定，无法自动读取时请使用手填。")
    tps_op, tps, cps_op, cps, classification = parsed.groups()
    fields = {
        "pdl1_tps": _score(tps_op, tps),
        "pdl1_cps": _score(cps_op, cps),
        "pdl1_result": classification.replace("(", "（").replace(")", "）"),
    }
    number = _text(record.get("实验室编号"))
    if number:
        fields["pdl1_source_record_id"] = number
    day = record.get("报告日期")
    if day:
        fields["pdl1_source_record_date"] = (
            day.strftime("%Y-%m-%d") if isinstance(day, date) else _text(day)
        )
    return fields


def _case_id(filename, form, ngs_values):
    file_code = _identity(Path(filename).stem)
    identifiers = {
        code for fields in (form, ngs_values or {})
        for key in ("sample_id", "样本编号", "送检编号", "样本ID", "条码号", "Barcode")
        if (code := _identity(fields.get(key))) and code not in {"--", "未提供", "NAN"}
    }
    if not identifiers or re.fullmatch(r"[A-Z]{2}\d{5,12}", file_code):
        identifiers.add(file_code)
    if len(identifiers) != 1 or "" in identifiers:
        raise ValueError("送检编号缺失或与主 Excel 冲突，请核对样本。")
    return identifiers.pop()


def import_ihc_workbook(file, *, filename, project_type, form, ngs_values=None):
    """Return source values and coordinates. Never select by patient name or row order."""
    if project_type != "lung_588_pdl1":
        raise ValueError("当前免疫组化送样表仅适用于肺癌 588 加 PD-L1 项目。")
    if not (file.filename or "").lower().endswith(".xlsx"):
        raise ValueError("免疫组化送样表须为 .xlsx 文件。")
    case_id = _case_id(filename, form, ngs_values)
    limit = max_upload_bytes()
    raw = file.file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("免疫组化表超过上传大小限制。")
    try:
        with ZipFile(BytesIO(raw)) as archive:
            if sum(entry.file_size for entry in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError("免疫组化表解压后过大。")
        book = load_workbook(BytesIO(raw), read_only=True, data_only=True, keep_links=False)
    except Exception as exc:
        raise ValueError("无法读取免疫组化工作簿，请检查文件格式和大小。") from exc
    try:
        sheet, row, record = _select_record(book, case_id)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("工作表内容损坏，无法读取免疫组化结果。") from exc
    finally:
        book.close()
    values = _fields(record)
    for key, value in values.items():
        for fields, origin in ((form, "手填结果"), (ngs_values or {}, "主 Excel")):
            for column in (key, *_RESULT_COLUMNS.get(key, ())):
                existing = fields.get(column)
                if _text(existing).upper() in {"", "--", "未提供", "NAN"}:
                    continue
                if key in {"pdl1_tps", "pdl1_cps"}:
                    agrees = parse_bounded_score(existing) == parse_bounded_score(value)
                else:
                    agrees = _text(existing) == _text(value)
                if not agrees:
                    raise ValueError(
                        f"免疫组化表与{origin}或来源编号不一致，请核对后只保留一份来源。"
                    )
    clone = _text(record.get("抗体克隆号"))
    if clone and not re.fullmatch(r"[a-zA-Z0-9 ._()/+\-]{1,40}", clone):
        raise ValueError("请核对送样表中的抗体克隆号。")
    # Keep the matched row's diagnosis separate from assay scores. It must
    # never silently override the clinical form or grant treatment eligibility.
    diagnosis = _text(record.get("临床诊断"))
    original = list(dict.fromkeys(
        text for name in ("clinical_diagnosis", "临床诊断", "诊断", "Clinical Diagnosis")
        if (text := _text((ngs_values or {}).get(name)))
        and text.upper() not in {"-", "--", "未提供", "未填写", "未知", "NAN"}
    ))
    if any(len(value) > 500 for value in [diagnosis, *original]):
        raise ValueError("送样表临床诊断过长，请核对列映射。")
    return {**form, **values, "_ihc_record": {
        "source": "ihc_workbook", "sheet": sheet, "row": row,
        "sha256": hashlib.sha256(raw).hexdigest(), "clone": clone,
        "fields": sorted(values),
        **({"diagnosis": diagnosis} if diagnosis else {}),
        **({"ngs_diagnoses": original} if original else {}),
    }}
