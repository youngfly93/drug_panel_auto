"""Populate review-only PAGEREF caches from a disposable PDF of the final layout."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from docx import Document
from docx.oxml.ns import qn

from reportgen.utils.docx_render import _docx_to_pdf


def _pages(text: str, titles: list[str]) -> list[str]:
    """Accept only a complete, ordered index on a single contents page."""
    for page in text.split("\f")[:10]:
        lines = [re.sub(r"\s+", "", line) for line in page.splitlines()]
        if "目录" not in lines:
            continue
        result = []
        for line in lines[lines.index("目录") + 1:]:
            if len(result) == len(titles):
                break
            title = re.sub(r"\s+", "", titles[len(result)])
            match = re.fullmatch(re.escape(title) + r"[.。…·]*(\d{1,4})", line)
            if match:
                result.append(match.group(1))
        if len(result) == len(titles):
            return result
    return []


def cache_review_pages(path: Path, logger) -> None:
    """Keep Word's live page references intact even if a preview cache is unavailable."""
    office = shutil.which("soffice") or shutil.which("libreoffice")
    extractor = shutil.which("pdftotext")
    if not office or not extractor:
        logger.warning("未安装分页工具，草稿目录将在 Word 打开时刷新")
        return
    doc = Document(path)
    fields = []
    for paragraph in doc.paragraphs:
        if any("PAGEREF _ReportGenToc_Draft" in (n.text or "")
               for n in paragraph._p.iter(qn("w:instrText"))):
            nodes = list(paragraph._p.iter(qn("w:t")))
            if len(nodes) < 2:
                raise ValueError("草稿目录域缺少标题或页码。")
            fields.append(("".join(n.text or "" for n in nodes[:-1]), nodes[-1]))
    if not fields:
        return
    with tempfile.TemporaryDirectory(prefix="review-toc-") as temp:
        folder = Path(temp)
        tmp = folder / "input.docx"
        shutil.copyfile(path, tmp)
        try:
            pdf = _docx_to_pdf(soffice=office, tmp_docx=tmp, workdir=folder,
                               profile_dir=folder / "profile", timeout_seconds=120)
            text = subprocess.check_output(
                [extractor, "-layout", str(pdf), "-"], timeout=30, encoding="utf-8"
            )
        except (OSError, RuntimeError, subprocess.SubprocessError):
            logger.warning("草稿分页工具未完成，保留可刷新的 Word 目录域")
            return
        pages = _pages(text, [title for title, _ in fields])
        if not pages:
            logger.warning("未定位到完整草稿目录，保留可刷新的 Word 目录域")
            return
        for (_, node), number in zip(fields, pages):
            node.text = number
        doc.save(path)
