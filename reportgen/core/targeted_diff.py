"""Compare target summaries using only the two rendered Word documents."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any
import re
import unicodedata

_EMPTY = {"", "-", "--", "—", "–", "/", "无"}
_LABELS = {
    "benefit": "潜在获益药物或证据等级",
    "caution": "慎用药物或证据等级",
    "merged": "合并列",
}
_TOTAL = re.compile(r"共检出体细胞变异:?(\d+)个")
_LINKED = re.compile(r"与靶向药物(?:用药)?相关的(?:临床)?变异[有共]?:?(\d+)个")


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def _drugs(text: str) -> str:
    value = _compact(text)
    return "" if value in _EMPTY else value


def _merge_state(tc: Any) -> str:
    nodes = tc.xpath("./w:tcPr/w:vMerge")
    if not nodes:
        return ""
    return (tc.xpath("./w:tcPr/w:vMerge/@w:val") or ["continue"])[0]


def targeted_snapshot(doc: Any, paragraphs: list[str]) -> dict[str, Any] | None:
    """Resolve merged cells from Word, independently of case_result and QA."""
    tables = []
    for table in doc.tables:
        if not table.rows:
            continue
        header = [_compact(c.text) for c in table.rows[0].cells]
        if (len(header) == 4 and "基因" in header[0] and "位点" in header[1]
                and "获益" in header[2] and any(t in header[3] for t in ("耐药", "慎重", "慎用"))):
            tables.append(table)
    if not tables:
        return None

    rows = []
    malformed = len(tables) != 1
    for row in tables[0].rows[1:]:
        # row.cells expands real w:vMerge continuations. Never infer drug
        # inheritance from an empty cell, even for adjacent identical genes.
        cells = row.cells
        physical = row._tr.tc_lst
        if len(cells) != 4 or len(physical) != 4:
            malformed = True
            continue
        gene = _compact(cells[0].text).upper()
        site = _compact(cells[1].text)
        if gene in _EMPTY and site in _EMPTY and not any(_drugs(c.text) for c in cells[2:]):
            continue
        if gene in _EMPTY or site in _EMPTY:
            malformed = True
        rows.append({
            "gene": gene, "site": site,
            "benefit": _drugs(cells[2].text), "caution": _drugs(cells[3].text),
            "merged": [_merge_state(c) for c in physical],
        })

    total = declared = None
    brands = None
    for paragraph in paragraphs:
        text = _compact(paragraph)
        if total is None and (match := _TOTAL.search(text)):
            total = int(match.group(1))
        if declared is None and (match := _LINKED.search(text)):
            declared = int(match.group(1))
        # The later immune-therapy paragraph has a similar caption but is
        # outside the targeted summary, including when the latter is empty.
        if brands is None and re.match(r"^2[.、]上表.*商品名", text):
            brands = re.findall(r"([^、,。:;\[\]]+)\[([^\]]+)\]", text)
    return {
        "rows": rows, "malformed": malformed, "somatic": total, "declared": declared,
        "linked": sum(bool(r["benefit"] or r["caution"]) for r in rows),
        "brands": brands,
    }


def _metrics(snapshot: dict) -> dict:
    return {
        "somatic": snapshot["somatic"], "declared": snapshot["declared"],
        "linked": snapshot["linked"], "displayed": len(snapshot["rows"]),
        "brands": len(snapshot["brands"]) if snapshot["brands"] is not None else None,
    }


def compare_targeted(ref: dict | None, cand: dict | None, limit: int) -> dict:
    """Keep counts, event identity, benefit/caution columns and layout independent."""
    issues: list[dict] = []
    samples: list[dict] = []

    def fail(code: str, message: str) -> None:
        issues.append({"level": "error", "code": "TARGETED_" + code, "message": message})

    if ref is None and cand is None:
        return {"status": "SKIP", "issues": [], "samples": []}
    for label, snap in (("客户终版", ref), ("生成稿", cand)):
        if snap is None:
            fail("TABLE_MISSING", f"{label}未找到靶药小结表。")
        elif snap["malformed"]:
            fail("TABLE_AMBIGUOUS", f"{label}的靶药表不唯一或位点行结构不完整。")
        elif snap["declared"] is not None and snap["linked"] != snap["declared"]:
            fail("COUNT_INCONSISTENT", f"{label}声明的药物相关位点数与表内非空药物行数不同。")
    if ref is None or cand is None:
        return {"status": "FAIL", "issues": issues, "samples": samples}

    before, after = _metrics(ref), _metrics(cand)
    for key, label in (("somatic", "体细胞变异数"), ("declared", "文字声明的药物相关位点数"),
                       ("linked", "表内药物相关位点数"), ("displayed", "展示行数")):
        if before[key] != after[key]:
            left = before[key] if before[key] is not None else "未识别"
            right = after[key] if after[key] is not None else "未识别"
            fail(key.upper() + "_COUNT", f"{label}与终版不同，终版 {left}，生成稿 {right}。")

    def indexed(rows):
        frequencies = Counter()
        result = {}
        for position, row in enumerate(rows, start=1):
            identity = (row["gene"], row["site"])
            frequencies[identity] += 1
            result[(*identity, frequencies[identity])] = {**row, "position": position}
        return result

    left, right = indexed(ref["rows"]), indexed(cand["rows"])
    reordered = left.keys() == right.keys() and list(left) != list(right)
    if reordered:
        fail("ORDER", "靶药小结位点顺序与终版不一致。")
    changed = defaultdict(list)
    for key in dict.fromkeys([*left, *right]):
        old, new = left.get(key), right.get(key)
        if old is None or new is None:
            fields = ["missing" if new is None else "extra"]
        else:
            fields = [field for field in _LABELS if old[field] != new[field]]
        for field in fields:
            changed[field].append(key[0])
        if reordered and old["position"] != new["position"]:
            fields.append("position")
        if fields and len(samples) < limit:
            samples.append({"gene": key[0], "site": key[1], "occurrence": key[2],
                            "fields": fields, "reference": old, "candidate": new})
    labels = {**_LABELS, "missing": "缺少位点", "extra": "新增位点"}
    for field, genes in changed.items():
        names = "、".join(list(dict.fromkeys(genes))[:8])
        fail(field.upper() + "_DIFF", f"{labels[field]}有差异，涉及 {names} 共 {len(genes)} 行。")
    if ref["brands"] != cand["brands"]:
        fail("BRANDS", "靶药商品名、通用名或顺序与终版不同。")
    return {
        "status": "FAIL" if issues else "PASS", "issues": issues, "samples": samples,
        "reference": before, "candidate": after,
        "brands": {"reference": ref["brands"], "candidate": cand["brands"]},
    }
