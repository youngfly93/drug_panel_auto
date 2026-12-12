"""Trace Part-3 prose back to workbook cells or panel overlay entries.

Only metadata leaves the request-local catalogue. Content similarity is a
candidate association, never approval or evidence of a clinical assertion.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from typing import Any, Iterable

from openpyxl.utils import get_column_letter


def compact(value: Any) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def matched_terms(value: str, terms: Iterable[str]) -> list[str]:
    text = compact(value)
    return [t for t in terms if compact(t) and compact(t) in text]


def term_windows(text: str, terms: Iterable[str], width: int = 20) -> set[str]:
    """Only use windows containing the match, never boilerplate elsewhere."""
    text = compact(text)
    windows = set()
    for term in terms:
        key = compact(term)
        if not key:
            continue
        start = text.find(key)
        while start >= 0:
            for i in range(max(0, start + len(key) - width), min(start + 1, len(text) - width + 1)):
                windows.add(text[i : i + width])
            start = text.find(key, start + len(key))
    return windows


class HistoryCatalog:
    """Index sources at load time, before any patient data is interpolated."""

    def __init__(self, config: dict):
        from pathlib import Path

        self.filename = Path(config.get("path") or "gene_knowledge_db.xlsx").name
        self.sheets = config.get("sheets") or {}
        self.entries = defaultdict(list)

    def add(self, gene, field, text, filename, location, scope=""):
        if not text:
            return
        sha = digest(text)
        meta = {
            "file": filename, "location": location, "scope": scope,
            "content_sha256": sha,
            "source_id": digest(f"{filename}|{location}|{sha}"),
        }
        self.entries[(gene.upper(), field)].append((compact(text), meta))
        return meta

    def cell(self, gene, field, text, frame, index, column, *, scope=""):
        if column is None or not text:
            return
        if field in {"clinical", "relation"}:
            sheet = self.sheets.get("drug_analysis", "用药提示解析")
        else:
            sheet = self.sheets.get("gene_analysis", "基因变异解析")
        letter = get_column_letter(int(frame.columns.get_loc(column)) + 1)
        meta = self.add(gene, field, text, self.filename, f"{sheet}!{letter}{index+2}", scope)
        meta["row"] = index + 2
        return meta

    def candidates(self, gene, field, value, terms, selected_rows=None):
        role = "mutation_analysis" if field == "mutation_narrative" else field
        text = compact(value)
        windows = term_windows(text, terms)
        matches = []
        for raw, meta in self.entries.get((gene, role), []):
            if selected_rows and meta.get("row") not in selected_rows:
                continue
            if not matched_terms(raw, terms):
                continue
            if raw in text or text in raw:
                matches.append({**meta, "match": "contained"})
            elif windows.intersection(term_windows(raw, terms)):
                matches.append({**meta, "match": "context"})
        if selected_rows and len(matches) == 1:
            matches[0]["match"] = "selected"
        return matches
