"""Preserve WordprocessingML invariants across the final office round trip."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from zipfile import ZipFile

from docx.oxml.ns import qn
from lxml import etree

_MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
_PART = re.compile(
    r"word/(document|styles|settings|header[0-9]+|footer[0-9]+|footnotes|endnotes|comments)\.xml"
)
_BORDERS = "top start left bottom end right insideH insideV tl2br tr2bl"
# ECMA-376 Part 4, Transitional wml.xsd. Only reorder property elements.
# Text, field runs, table cells, and range contents keep their original order.
_ORDERS = {
    "pPr": (
        "pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr "
        "suppressLineNumbers pBdr shd tabs suppressAutoHyphens kinsoku wordWrap "
        "overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi adjustRightInd "
        "snapToGrid spacing ind contextualSpacing mirrorIndents suppressOverlap "
        "jc textDirection textAlignment textboxTightWrap outlineLvl divId cnfStyle "
        "rPr sectPr pPrChange"
    ),
    "tcBorders": _BORDERS,
    "tblBorders": _BORDERS,
    "tblPr": (
        "tblStyle tblpPr tblOverlap bidiVisual tblStyleRowBandSize tblStyleColBandSize "
        "tblW jc tblCellSpacing tblInd tblBorders shd tblLayout tblCellMar tblLook "
        "tblCaption tblDescription tblPrChange"
    ),
    "sdtPr": (
        "rPr alias tag id lock placeholder temporary showingPlcHdr dataBinding "
        "label tabIndex equation comboBox date docPartObj docPartList dropDownList "
        "picture richText text citation group bibliography"
    ),
    "compat": (
        "balanceSingleByteDoubleByteWidth doNotExpandShiftReturn usePrinterMetrics "
        "doNotUseHTMLParagraphAutoSpacing compatSetting"
    ),
    "settings": "updateFields compat docVars themeFontLang",
}
_ORDER = {
    qn("w:" + name): {qn("w:" + key): i for i, key in enumerate(keys.split())}
    for name, keys in _ORDERS.items()
}


def _sort_properties(element, order):
    known = [child for child in element if child.tag in order]
    ordered = sorted(known, key=lambda x: order[x.tag])
    if known != ordered:
        # Leave extension elements in their existing slots.
        replacements = iter(ordered)
        element[:] = [next(replacements) if child.tag in order else child for child in element]


def _repair_bookmarks(root):
    ident, name = qn("w:id"), qn("w:name")
    ends = {n.get(ident): n for n in root.iter(qn("w:bookmarkEnd"))}
    starts = list(root.iter(qn("w:bookmarkStart")))
    paired = {n.get(name) for n in starts if n.get(ident) in ends}
    used = set()
    for start in starts:
        key, label = start.get(ident), start.get(name)
        end = ends.pop(key, None)
        if end is None and label in paired:
            # A repeated fragment left an extra start for an intact range.
            start.getparent().remove(start)
            continue
        if end is None:
            end = etree.Element(qn("w:bookmarkEnd"), {ident: key})
            start.addnext(end)
        if label in used:
            # Word bookmark names must be unique. Keep the first target and
            # remove only redundant boundary tags, never intervening content.
            start.getparent().remove(start)
            end.getparent().remove(end)
        else:
            used.add(label)
    for end in ends.values():
        end.getparent().remove(end)


def _repair_table_style_ids(roots):
    """Office can assign a character and a table style the same numeric id."""
    styles = roots.get("word/styles.xml")
    if styles is None:
        return
    style_id, kind, val = qn("w:styleId"), qn("w:type"), qn("w:val")
    by_id = {}
    for style in styles.iter(qn("w:style")):
        by_id.setdefault(style.get(style_id), []).append(style)
    mapping = {}
    for key, group in by_id.items():
        tables = [s for s in group if s.get(kind) == "table"]
        if not key or len(group) < 2 or len(tables) != 1:
            continue
        new = f"ReportGenTable{key}"
        while new in by_id or new in mapping.values():
            new += "_"
        tables[0].set(style_id, new)
        mapping[key] = new
    if not mapping:
        return
    for root in roots.values():
        for ref in root.iter(qn("w:tblStyle"), qn("w:defaultTableStyle")):
            if ref.get(val) in mapping:
                ref.set(val, mapping[ref.get(val)])
    for style in styles.iter(qn("w:style")):
        if style.get(kind) == "table":
            base = style.find(qn("w:basedOn"))
            if base is not None and base.get(val) in mapping:
                base.set(val, mapping[base.get(val)])


def _normalize(roots):
    _repair_table_style_ids(roots)
    used = set()
    next_id = 1
    for path, root in roots.items():
        if path == "word/document.xml":
            _repair_bookmarks(root)
        for node in root.iter():
            if order := _ORDER.get(node.tag):
                _sort_properties(node, order)
            # Namespace pruning can strand obsolete tokens in mc:Ignorable.
            # Unlike Ignorable, a missing Choice/@Requires must fail QA.
            if _MC + "Ignorable" in node.attrib:
                prefixes = node.get(_MC + "Ignorable").split()
                value = " ".join(p for p in prefixes if p in node.nsmap)
                if value:
                    node.set(_MC + "Ignorable", value)
                else:
                    del node.attrib[_MC + "Ignorable"]
        for prop in root.iter(qn("wp:docPr")):
            key = prop.get("id")
            if key in used:
                while str(next_id) in used:
                    next_id += 1
                key = str(next_id)
                prop.set("id", key)
            used.add(key)


def _parts(archive):
    return {
        name: etree.fromstring(archive.read(name), etree.XMLParser(resolve_entities=False))
        for name in archive.namelist() if _PART.fullmatch(name)
    }


def normalize_word_package(path):
    """Replace only the repaired copy after all XML parts have serialized."""
    path = Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent, suffix=".docx", delete=False) as tmp:
        target = Path(tmp.name)
    try:
        with ZipFile(path) as source, ZipFile(target, "w") as output:
            roots = _parts(source)
            _normalize(roots)
            for item in source.infolist():
                root = roots.get(item.filename)
                raw = source.read(item) if root is None else etree.tostring(
                    root, encoding="UTF-8", xml_declaration=True, standalone=True,
                )
                output.writestr(item, raw)
        os.replace(target, path)
    finally:
        target.unlink(missing_ok=True)


def check_word_package(path):
    """Check final bytes independently. Do not expose document text in QA."""
    with ZipFile(path) as archive:
        roots = _parts(archive)
    failures = set()
    styles = roots.get("word/styles.xml")
    if styles is not None:
        style_ids = [s.get(qn("w:styleId")) for s in styles.iter(qn("w:style"))]
        if len(set(style_ids)) != len(style_ids):
            failures.add("style_id")
    ids = set()
    for root in roots.values():
        for node in root.iter():
            if order := _ORDER.get(node.tag):
                positions = [order[x.tag] for x in node if x.tag in order]
                if positions != sorted(positions):
                    failures.add("property_order")
            for attr in (_MC + "Ignorable", "Requires"):
                if any(p not in node.nsmap for p in node.get(attr, "").split()):
                    failures.add("unbound_prefix")
        for prop in root.iter(qn("wp:docPr")):
            if prop.get("id") in ids:
                failures.add("drawing_id")
            ids.add(prop.get("id"))
    main = roots["word/document.xml"]
    starts = list(main.iter(qn("w:bookmarkStart")))
    keys = [n.get(qn("w:id")) for n in starts]
    labels = [n.get(qn("w:name")) for n in starts]
    ends = [n.get(qn("w:id")) for n in main.iter(qn("w:bookmarkEnd"))]
    if len(set(labels)) != len(starts) or len(set(keys)) != len(keys) or sorted(keys) != sorted(ends):
        failures.add("bookmarks")
    return {"status": "FAIL" if failures else "PASS", "errors": sorted(failures)}
