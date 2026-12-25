#!/usr/bin/env python3
"""
Template Bridge for 358-Gene Colorectal Cancer Reports.

This module bridges the gap between the existing reportgen data layer
and the Jinja2 template requirements for the 358-gene panel.

Key responsibilities:
1. Fix ExistIn552 filtering (numeric 1/0 vs Chinese labels)
2. Generate 'variants' table with template-expected columns
3. Generate 'summary_variants' table
4. Generate 'undetected_genes' table
5. Add MSI/TMB summary fields

Python 3.9 compatible.
"""

import inspect
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import yaml

from reportgen.knowledge import GeneKnowledgeProvider
from reportgen.core.validation import build_msi_fields, build_tmb_fields
from reportgen.models.excel_data import ExcelDataSource
from reportgen.models.report_data import ReportData
from reportgen.rules.cnv import cnv_kind, cnv_observation, cnv_source_summary, source_status
from reportgen.rules.approved_drugs import (
    EXCLUDE_IF_LISTED_IN_PART2,
    normalize_display_mode,
    select_approved_drug_rows,
)
from reportgen.rules.targeted_drugs import (
    load_targeted_drug_rule_context,
    reviewed_variant_hgvs_matches,
    reviewed_variant_transcript_matches,
    select_reviewed_variant_rule_by_hgvs,
)
from reportgen.utils.hgvs_utils import (
    infer_variant_type_cn,
    normalize_c_hgvs_display_text,
)
from reportgen.utils.text_utils import norm_text as _norm_text


LOGGER = logging.getLogger("reportgen")

# Panel gene definitions for 358-gene colorectal cancer panel.
#
# Defaults are kept in-code for backwards compatibility. For production, keep
# the rule sets in `panels/<panel_id>/rules/crc.yaml` so that medical "口径"
# updates do not require a code release.
_DEFAULT_CLASS_I_GENES = {
    "KRAS",
    "NRAS",
    "BRAF",
    "PIK3CA",
    "ERBB2",
    "HER2",
    "MLH1",
    "MSH2",
    "MSH6",
    "PMS2",
    "EPCAM",
}

_DEFAULT_CLASS_II_GENES = {
    "APC",
    "TP53",
    "SMAD4",
    "PTEN",
    "STK11",
    "FBXW7",
}

_DEFAULT_CRC_IMPORTANT_GENES = {
    "KRAS",
    "NRAS",
    "BRAF",
    "MLH1",
    "MSH2",
    "MSH6",
    "PMS2",
    "HER2",
    "NTRK1",
    "NTRK2",
    "NTRK3",
    "TP53",
    "APC",
    "PIK3CA",
    "SMAD4",
    "FBXW7",
    "RNF43",
    "CTNNB1",
    "KMT2D",
    "ACVR2A",
    "TCF7L2",
    "ATM",
    "FAT4",
    "KMT2C",
    "ARID1A",
    "LRP1B",
    "PTEN",
    "FAT1",
    "ZFHX3",
    "AMER1",
    "GNAS",
    "ERBB3",
    "PTPRT",
    "NF1",
    "MUTYH",
    "ERBB2",
    "SETD2",
}

_DEFAULT_IMMUNE_POSITIVE_GENES = {
    "MLH1",
    "MSH2",
    "MSH6",
    "PMS2",
    "POLE",
    "POLD1",
    "CD274",
    "PDCD1LG2",
    "TET1",
    "PMS1",
    "ERCC2",
    "ERCC3",
    "ERCC4",
    "ERCC5",
    "BRCA1",
    "MRE11A",
    "NBN",
    "RAD50",
    "RAD51",
    "RAD51B",
    "RAD51D",
    "RAD52",
    "RAD54L",
    "BRCA2",
    "BRIP1",
    "FANCA",
    "FANCC",
    "PALB2",
    "RAD51C",
    "BLM",
    "ATM",
    "ATR",
    "CHEK1",
    "CHEK2",
    "MDC1",
    "MUTYH",
    "PARP1",
    "RECQL4",
    "ARID1A",
    "ATRX",
    "FANCM",
    "PRKDC",
    "CDK12",
    "MLH3",
    "MSH3",
    "FANCI",
    "ARID1B",
    "ARID2",
    "KRAS",
    "SERPINB3",
    "SERPINB4",
    "PBRM1",
    "TP53",
}

_DEFAULT_IMMUNE_NEGATIVE_GENES = {
    "PTEN",
    "JAK1",
    "JAK2",
    "B2M",
    "CTNNB1",
    "KEAP1",
    "EGFR",
    "ALK",
    "MET",
    "STK11",
    "IFNGR1",
    "IFNGR2",
}

_DEFAULT_IMMUNE_HYPERPROGRESSION_GENES = {
    "MDM2",
    "MDM4",
    "DNMT3A",
    "EGFR",
    "CCND1",
    "FGF3",
    "FGF4",
    "FGF19",
}

_DEFAULT_IMMUNE_POSITIVE_ROWS = [
    {"key": "MLH1", "genes": ["MLH1"], "mode": "direct"},
    {"key": "MSH2", "genes": ["MSH2"], "mode": "direct"},
    {"key": "MSH6", "genes": ["MSH6"], "mode": "direct"},
    {"key": "PMS2", "genes": ["PMS2"], "mode": "direct"},
    {"key": "POLE", "genes": ["POLE"], "mode": "direct"},
    {"key": "POLD1", "genes": ["POLD1"], "mode": "direct"},
    {"key": "CD274", "genes": ["CD274"], "mode": "direct"},
    {"key": "PDCD1LG2", "genes": ["PDCD1LG2"], "mode": "direct"},
    {"key": "PBRM1", "genes": ["PBRM1"], "mode": "direct"},
    {"key": "KRAS", "genes": ["KRAS"], "mode": "direct"},
    {"key": "KRAS_TP53", "genes": ["TP53", "KRAS"], "mode": "co_mutation"},
    {"key": "TET1", "genes": ["TET1"], "mode": "direct"},
    {"key": "SERPINB3", "genes": ["SERPINB3"], "mode": "direct"},
    {"key": "SERPINB4", "genes": ["SERPINB4"], "mode": "direct"},
    {
        "key": "DDR",
        "genes": [
            "ATM",
            "ATR",
            "BRCA1",
            "BRCA2",
            "PALB2",
            "CHEK2",
            "ARID1A",
            "ATRX",
            "CDK12",
            "FANCI",
            "FANCM",
            "MRE11A",
            "NBN",
            "RAD50",
            "RAD51",
        ],
        "mode": "gene_group",
    },
]

_DEFAULT_IMMUNE_NEGATIVE_ROWS = [
    {"key": "PTEN", "genes": ["PTEN"], "mode": "direct"},
    {"key": "JAK1", "genes": ["JAK1"], "mode": "direct"},
    {"key": "JAK2", "genes": ["JAK2"], "mode": "direct"},
    {"key": "B2M", "genes": ["B2M"], "mode": "direct"},
    {"key": "CTNNB1", "genes": ["CTNNB1"], "mode": "direct"},
    {
        "key": "EGFR_L858R",
        "genes": ["EGFR"],
        "mode": "variant_pattern",
        "patterns": ["L858R", "EX19"],
    },
    {"key": "ALK", "genes": ["ALK"], "mode": "direct"},
    {"key": "MET", "genes": ["MET"], "mode": "direct"},
    {"key": "STK11", "genes": ["STK11"], "mode": "direct"},
    {"key": "KRAS_STK11", "genes": ["KRAS", "STK11"], "mode": "co_mutation"},
    {"key": "KEAP1", "genes": ["KEAP1"], "mode": "direct"},
    {"key": "IFNGR12", "genes": ["IFNGR1", "IFNGR2"], "mode": "gene_group"},
]

_DEFAULT_IMMUNE_HYPERPROGRESSION_ROWS = [
    {"key": "MDM2", "genes": ["MDM2"], "mode": "direct"},
    {"key": "MDM4", "genes": ["MDM4"], "mode": "direct"},
    {"key": "DNMT3A", "genes": ["DNMT3A"], "mode": "direct"},
    {"key": "EGFR_AMP", "genes": ["EGFR"], "mode": "cnv_amp", "match": "扩增"},
    {"key": "CCND1", "genes": ["CCND1"], "mode": "direct"},
    {"key": "FGF3", "genes": ["FGF3"], "mode": "direct"},
    {"key": "FGF4", "genes": ["FGF4"], "mode": "direct"},
    {"key": "FGF19", "genes": ["FGF19"], "mode": "direct"},
]

_DEFAULT_PANEL_DISPLAY_GENES = [
    {"name": "BRAF", "transcript": "NM_004333.4", "chromosome": "7"},
    {"name": "ERBB2", "transcript": "NM_004448.4", "chromosome": "17"},
    {"name": "NRAS", "transcript": "NM_002524.5", "chromosome": "1"},
    {"name": "PIK3CA", "transcript": "NM_006218.4", "chromosome": "3"},
    {"name": "SMAD4", "transcript": "NM_005359.6", "chromosome": "18"},
    {"name": "MLH1", "transcript": "NM_000249.4", "chromosome": "3"},
    {"name": "MSH2", "transcript": "NM_000251.3", "chromosome": "2"},
    {"name": "MSH6", "transcript": "NM_000179.3", "chromosome": "2"},
    {"name": "PMS2", "transcript": "NM_000535.7", "chromosome": "7"},
    {"name": "PTEN", "transcript": "NM_000314.8", "chromosome": "10"},
    {"name": "AKT1", "transcript": "NM_001014431.2", "chromosome": "14"},
    {"name": "EGFR", "transcript": "NM_005228.5", "chromosome": "7"},
    {"name": "MET", "transcript": "NM_000245.4", "chromosome": "7"},
    {"name": "RET", "transcript": "NM_020975.6", "chromosome": "10"},
    {"name": "ROS1", "transcript": "NM_002944.2", "chromosome": "6"},
    {"name": "ALK", "transcript": "NM_004304.5", "chromosome": "2"},
    {"name": "KRAS", "transcript": "NM_033360.4", "chromosome": "12"},
    {"name": "APC", "transcript": "NM_000038.6", "chromosome": "5"},
    {"name": "TP53", "transcript": "NM_000546.6", "chromosome": "17"},
]

_DEFAULT_NCCN_RESULT_ROWS = [
    {"key": "EGFR_EX18", "genes": ["EGFR"], "match": "外显子18"},
    {"key": "EGFR_EX19", "genes": ["EGFR"], "match": "外显子19"},
    {"key": "EGFR_EX20", "genes": ["EGFR"], "match": "外显子20"},
    {"key": "EGFR_EX21", "genes": ["EGFR"], "match": "外显子21"},
    {"key": "KRAS_EX2", "genes": ["KRAS"], "match": "外显子2"},
    {"key": "KRAS_EX3", "genes": ["KRAS"], "match": "外显子3"},
    {"key": "KRAS_EX4", "genes": ["KRAS"], "match": "外显子4"},
    {"key": "ALK_FUSION", "genes": ["ALK"], "match": "融合"},
    {"key": "ROS1_FUSION", "genes": ["ROS1"], "match": "融合"},
    {"key": "RET_FUSION", "genes": ["RET"], "match": "融合"},
    {"key": "ERBB2_MUT", "genes": ["ERBB2"], "match": "突变"},
    {"key": "ERBB2_AMP", "genes": ["ERBB2"], "match": "扩增"},
    {"key": "PIK3CA_EX10", "genes": ["PIK3CA"], "match": "外显子10"},
    {"key": "PIK3CA_EX21", "genes": ["PIK3CA"], "match": "外显子21"},
    {"key": "MET_EX14SKIP", "genes": ["MET"], "match": "外显子14跳跃"},
    {"key": "MET_AMP", "genes": ["MET"], "match": "扩增"},
    {"key": "NRAS_EX2", "genes": ["NRAS"], "match": "外显子2"},
    {"key": "NRAS_EX3", "genes": ["NRAS"], "match": "外显子3"},
    {"key": "NRAS_EX4", "genes": ["NRAS"], "match": "外显子4"},
    {"key": "BRAF_V600", "genes": ["BRAF"], "match": "密码子600"},
    {"key": "FGFR123_MUT", "genes": ["FGFR1", "FGFR2", "FGFR3"], "match": "突变"},
    {
        "key": "FGFR123_FUSION",
        "genes": ["FGFR1", "FGFR2", "FGFR3"],
        "match": "融合",
    },
    {"key": "NTRK123_FUSION", "genes": ["NTRK1", "NTRK2", "NTRK3"], "match": "融合"},
    {"key": "KIT_EX9", "genes": ["KIT"], "match": "外显子9"},
    {"key": "KIT_EX11", "genes": ["KIT"], "match": "外显子11"},
    {"key": "KIT_EX13", "genes": ["KIT"], "match": "外显子13"},
    {"key": "KIT_EX17", "genes": ["KIT"], "match": "外显子17"},
    {"key": "PDGFRA_EX12", "genes": ["PDGFRA"], "match": "外显子12"},
    {"key": "PDGFRA_EX14", "genes": ["PDGFRA"], "match": "外显子14"},
    {"key": "PDGFRA_EX18", "genes": ["PDGFRA"], "match": "外显子18"},
    {"key": "BRCA12_MUT", "genes": ["BRCA1", "BRCA2"], "match": "突变"},
    {"key": "IDH12_MUT", "genes": ["IDH1", "IDH2"], "match": "突变"},
]

# Part-2 drug list display default. Individual Panel packages may opt into full
# display without changing the global behavior of legacy callers.
DRUG_DISPLAY_MAX_ITEMS = 5

# ---------------------------------------------------------------------------
# PanelConfig: immutable, instance-based gene classification container
# ---------------------------------------------------------------------------

@dataclass
class PanelConfig:
    """Encapsulates gene classification sets for a specific panel.

    Replaces the legacy module-level global variables, enabling thread-safe
    and multi-panel usage.
    """

    class_i_genes: Set[str] = field(
        default_factory=lambda: set(_DEFAULT_CLASS_I_GENES)
    )
    class_ii_genes: Set[str] = field(
        default_factory=lambda: set(_DEFAULT_CLASS_II_GENES)
    )
    crc_important_genes: Set[str] = field(
        default_factory=lambda: set(_DEFAULT_CRC_IMPORTANT_GENES)
    )
    # Compatibility field name retained for callers, while new panel packages
    # may declare a neutral ``important_genes`` key in their rule file.
    variant_filter_columns: List[str] = field(
        default_factory=lambda: ["ExistInsmall358", "ExistInsmall301"]
    )
    variant_filter_values: List[str] = field(default_factory=lambda: ["1"])
    use_crc_defaults: bool = True
    immune_positive_genes: Set[str] = field(
        default_factory=lambda: set(_DEFAULT_IMMUNE_POSITIVE_GENES)
    )
    immune_negative_genes: Set[str] = field(
        default_factory=lambda: set(_DEFAULT_IMMUNE_NEGATIVE_GENES)
    )
    immune_hyperprogression_genes: Set[str] = field(
        default_factory=lambda: set(_DEFAULT_IMMUNE_HYPERPROGRESSION_GENES)
    )
    immune_positive_rows: List[Dict[str, Any]] = field(
        default_factory=lambda: [dict(x) for x in _DEFAULT_IMMUNE_POSITIVE_ROWS]
    )
    immune_negative_rows: List[Dict[str, Any]] = field(
        default_factory=lambda: [dict(x) for x in _DEFAULT_IMMUNE_NEGATIVE_ROWS]
    )
    immune_hyperprogression_rows: List[Dict[str, Any]] = field(
        default_factory=lambda: [
            dict(x) for x in _DEFAULT_IMMUNE_HYPERPROGRESSION_ROWS
        ]
    )
    # Preserve the distinction between an omitted category (legacy defaults)
    # and a panel that explicitly declares an empty category to disable it.
    declared_immune_categories: Set[str] = field(default_factory=set)
    immune_module_enabled: bool = True
    chemotherapy_module_enabled: bool = True
    panel_display_genes: List[Dict[str, str]] = field(
        default_factory=lambda: [dict(x) for x in _DEFAULT_PANEL_DISPLAY_GENES]
    )
    reviewed_variant_overrides: List[Dict[str, Any]] = field(default_factory=list)
    blocked_reviewed_variant_overrides: List[Dict[str, Any]] = field(
        default_factory=list
    )
    approved_drug_rows: List[Dict[str, str]] = field(default_factory=list)
    # Panel-owned policy for the 2.2 approved-drug table. Legacy panels keep a
    # fixed table; CRC358 may subtract drugs already visible in final Part 2.1.
    approved_drug_rows_display_mode: str = "fixed"
    # None means render every reviewed drug in Part 2. A positive integer keeps
    # the historical compact summary behavior for panels that explicitly opt in.
    drug_display_max_items: Optional[int] = DRUG_DISPLAY_MAX_ITEMS
    nccn_result_rows: List[Dict[str, Any]] = field(
        default_factory=lambda: [dict(x) for x in _DEFAULT_NCCN_RESULT_ROWS]
    )
    lung_guideline_drug_rows: List[Dict[str, Any]] = field(default_factory=list)
    chemotherapy_rule: Dict[str, Any] = field(default_factory=dict)

    @property
    def all_immune_genes(self) -> Set[str]:
        return (
            self.immune_positive_genes
            | self.immune_negative_genes
            | self.immune_hyperprogression_genes
        )


def _resolve_config_path(
    base_path: Optional[str] = None,
    *,
    panel_id: Optional[str] = None,
    config_path: Optional[str] = None,
) -> Optional[Path]:
    """Find the CRC panel config file, preferring panel-package rules."""
    candidates: List[Path] = []
    if config_path:
        candidates.append(Path(str(config_path)).expanduser())

    panel_ids = [str(panel_id or "").strip()]
    if not panel_ids[0]:
        panel_ids = ["crc_358_msi"]

    if base_path:
        bp = Path(str(base_path)).expanduser().resolve()
        for pid in panel_ids:
            if pid:
                candidates.append(bp / "panels" / pid / "rules" / "crc.yaml")
        if panel_ids == ["crc_358_msi"]:
            candidates.append(bp / "config" / "panels" / "crc_358.yaml")
    project_root = Path(__file__).resolve().parents[2]
    for pid in panel_ids:
        if pid:
            candidates.append(project_root / "panels" / pid / "rules" / "crc.yaml")
            candidates.append(Path("panels") / pid / "rules" / "crc.yaml")
    if panel_ids == ["crc_358_msi"]:
        candidates.append(Path("config") / "panels" / "crc_358.yaml")
        candidates.append(project_root / "config" / "panels" / "crc_358.yaml")
    for p in candidates:
        if p.exists() and p.is_file():
            return p.resolve()
    return None


def _resolve_guideline_tables_path(
    base_path: Optional[str] = None,
    *,
    panel_id: Optional[str] = None,
    config_path: Optional[Path] = None,
) -> Optional[Path]:
    """Find the guideline table rule file next to a panel package."""
    candidates: List[Path] = []
    if config_path is not None:
        candidates.append(config_path.parent / "guideline_tables.yaml")

    panel_ids = [str(panel_id or "").strip()]
    if not panel_ids[0]:
        panel_ids = ["crc_358_msi"]

    if base_path:
        bp = Path(str(base_path)).expanduser().resolve()
        for pid in panel_ids:
            if pid:
                candidates.append(bp / "panels" / pid / "rules" / "guideline_tables.yaml")

    project_root = Path(__file__).resolve().parents[2]
    for pid in panel_ids:
        if pid:
            candidates.append(project_root / "panels" / pid / "rules" / "guideline_tables.yaml")
            candidates.append(Path("panels") / pid / "rules" / "guideline_tables.yaml")

    for path in candidates:
        if path.exists() and path.is_file():
            return path.resolve()
    return None


def _load_guideline_tables_rule(
    *,
    base_path: Optional[str],
    panel_id: Optional[str],
    config_path: Optional[Path],
) -> Dict[str, Any]:
    path = _resolve_guideline_tables_path(
        base_path,
        panel_id=panel_id,
        config_path=config_path,
    )
    if path is None:
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}

    # Closely related products may deliberately share the same fixed report
    # contract. Keep one source file and make the inheritance explicit so the
    # 329/588 drug copy, regimen rows and display order cannot silently drift.
    source_panel_id = str(raw.get("source_panel_id") or "").strip()
    if source_panel_id:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", source_panel_id):
            return {}
        project_root = Path(__file__).resolve().parents[2]
        source_path = (
            project_root
            / "panels"
            / source_panel_id
            / "rules"
            / "guideline_tables.yaml"
        )
        if source_path.resolve() == path.resolve() or not source_path.is_file():
            return {}
        try:
            inherited = yaml.safe_load(source_path.read_text(encoding="utf-8")) or {}
        except Exception:
            return {}
        return inherited if isinstance(inherited, dict) else {}
    return raw


def _resolve_drugs_rule_path(
    base_path: Optional[str] = None,
    *,
    panel_id: Optional[str] = None,
    config_path: Optional[Path] = None,
) -> Optional[Path]:
    """Find the drug-display rule file next to a panel package."""
    candidates: List[Path] = []
    if config_path is not None:
        candidates.append(config_path.parent / "drugs.yaml")

    panel_ids = [str(panel_id or "").strip()]
    if not panel_ids[0]:
        panel_ids = ["crc_358_msi"]

    if base_path:
        bp = Path(str(base_path)).expanduser().resolve()
        for pid in panel_ids:
            if pid:
                candidates.append(bp / "panels" / pid / "rules" / "drugs.yaml")

    project_root = Path(__file__).resolve().parents[2]
    for pid in panel_ids:
        if pid:
            candidates.append(project_root / "panels" / pid / "rules" / "drugs.yaml")
            candidates.append(Path("panels") / pid / "rules" / "drugs.yaml")

    for path in candidates:
        if path.exists() and path.is_file():
            return path.resolve()
    return None


def _load_drugs_rule(
    *,
    base_path: Optional[str],
    panel_id: Optional[str],
    config_path: Optional[Path],
) -> Dict[str, Any]:
    path = _resolve_drugs_rule_path(
        base_path,
        panel_id=panel_id,
        config_path=config_path,
    )
    if path is None:
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _resolve_biomarkers_rule_path(
    base_path: Optional[str] = None,
    *,
    panel_id: Optional[str] = None,
    config_path: Optional[Path] = None,
) -> Optional[Path]:
    """Find the biomarker rule file next to a panel package."""
    candidates: List[Path] = []
    if config_path is not None:
        candidates.append(config_path.parent / "biomarkers.yaml")

    panel_ids = [str(panel_id or "").strip()]
    if not panel_ids[0]:
        panel_ids = ["crc_358_msi"]

    if base_path:
        bp = Path(str(base_path)).expanduser().resolve()
        for pid in panel_ids:
            if pid:
                candidates.append(bp / "panels" / pid / "rules" / "biomarkers.yaml")

    project_root = Path(__file__).resolve().parents[2]
    for pid in panel_ids:
        if pid:
            candidates.append(project_root / "panels" / pid / "rules" / "biomarkers.yaml")
            candidates.append(Path("panels") / pid / "rules" / "biomarkers.yaml")

    for path in candidates:
        if path.exists() and path.is_file():
            return path.resolve()
    return None


def _load_biomarkers_rule(
    *,
    base_path: Optional[str],
    panel_id: Optional[str],
    config_path: Optional[Path],
) -> Dict[str, Any]:
    path = _resolve_biomarkers_rule_path(
        base_path,
        panel_id=panel_id,
        config_path=config_path,
    )
    if path is None:
        return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}

    source_panel_id = str(raw.get("source_panel_id") or "").strip()
    if source_panel_id:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", source_panel_id):
            return {}
        project_root = Path(__file__).resolve().parents[2]
        source_path = (
            project_root / "panels" / source_panel_id / "rules" / "biomarkers.yaml"
        )
        if source_path.resolve() == path.resolve() or not source_path.is_file():
            return {}
        try:
            inherited = yaml.safe_load(source_path.read_text(encoding="utf-8")) or {}
        except Exception:
            return {}
        return inherited if isinstance(inherited, dict) else {}
    return raw


def _as_upper_gene_list(value: Any) -> List[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(x).strip().upper() for x in value if str(x).strip()]


def _extract_immune_gene_tables(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    biomarkers = raw.get("biomarkers")
    if not isinstance(biomarkers, dict):
        return {}
    tables = biomarkers.get("immune_gene_tables")
    return tables if isinstance(tables, dict) else {}


def _normalize_immune_rows(tables: Dict[str, Any], category: str) -> List[Dict[str, Any]]:
    section = tables.get(category)
    if not isinstance(section, dict):
        return []
    rows = section.get("rows")
    if not isinstance(rows, list):
        return []

    normalized: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if row.get("runtime_eligible") is False:
            continue
        key = str(row.get("key") or "").strip()
        genes = _as_upper_gene_list(row.get("genes"))
        if not key or not genes:
            continue
        item: Dict[str, Any] = {
            "key": key,
            "genes": genes,
            "mode": str(row.get("mode") or "direct").strip() or "direct",
        }
        if row.get("display") is not None:
            item["display"] = str(row.get("display") or "").strip()
        if row.get("interpretation") is not None:
            item["interpretation"] = str(row.get("interpretation") or "").strip()
        if row.get("match") is not None:
            item["match"] = str(row.get("match") or "").strip()
        for selector_key in (
            "transcript",
            "c_hgvs",
            "p_hgvs",
            "variant_level",
            "review_status",
            "secondary_review_status",
            "review_basis",
        ):
            if row.get(selector_key) is not None:
                item[selector_key] = row.get(selector_key)
        item["runtime_eligible"] = row.get("runtime_eligible", True)
        if "cnv_review" in row:
            item["cnv_review"] = row["cnv_review"] is True
        patterns = row.get("patterns")
        if isinstance(patterns, str):
            patterns = [patterns]
        if isinstance(patterns, list):
            item["patterns"] = [str(x).strip() for x in patterns if str(x).strip()]
        selectors = row.get("selectors")
        if isinstance(selectors, list):
            normalized_selectors: List[Dict[str, Any]] = []
            for selector in selectors:
                if not isinstance(selector, dict):
                    continue
                selector_item = dict(selector)
                selector_genes = _as_upper_gene_list(selector.get("genes"))
                if not selector_genes:
                    continue
                selector_item["genes"] = selector_genes
                normalized_selectors.append(selector_item)
            if normalized_selectors:
                item["selectors"] = normalized_selectors
        normalized.append(item)
    return normalized


def _normalize_immune_gene_sets(tables: Dict[str, Any]) -> Dict[str, Set[str]]:
    normalized: Dict[str, Set[str]] = {}
    for category in ("positive", "negative", "hyperprogression"):
        section = tables.get(category)
        if not isinstance(section, dict):
            continue
        genes = _as_upper_gene_list(section.get("genes"))
        if genes:
            normalized[category] = set(genes)
    return normalized


def _normalize_approved_drug_rows(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return []
    rows = raw.get("approved_drug_rows")
    if not isinstance(rows, list):
        return []
    return [
        dict(row)
        for row in rows
        if isinstance(row, dict) and row.get("enabled") is not False
    ]


def _normalize_nccn_result_rows(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, dict):
        return []
    tables = raw.get("guideline_tables")
    if not isinstance(tables, dict):
        return []
    nccn = tables.get("nccn_results")
    if not isinstance(nccn, dict):
        return []
    rows = nccn.get("rows")
    if not isinstance(rows, list):
        return []

    normalized: List[Dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = str(row.get("key") or "").strip()
        genes = row.get("genes")
        match = str(row.get("match") or row.get("exon_filter") or "").strip()
        if isinstance(genes, str):
            genes = [genes]
        if not key or not isinstance(genes, list):
            continue
        clean_genes = [str(g).strip().upper() for g in genes if str(g).strip()]
        if not clean_genes:
            continue
        item = {"key": key, "genes": clean_genes, "match": match}
        if row.get("display") is not None:
            item["display"] = str(row.get("display") or "").strip()
        normalized.append(item)
    return normalized


def _normalize_lung_guideline_drug_rows(
    raw: Any, *, panel_id: Optional[str] = None, template_id: str = ""
) -> List[Dict[str, Any]]:
    """Load the fixed lung-guideline rows without losing display metadata."""
    if not isinstance(raw, dict):
        return []
    tables = raw.get("guideline_tables")
    if not isinstance(tables, dict):
        return []
    section = tables.get("lung_guideline_drug_results")
    if not isinstance(section, dict):
        return []
    rows = section.get("rows")
    if not isinstance(rows, list):
        return []

    revision = (section.get("template_revisions") or {}).get(template_id) or {}
    if not panel_id or revision.get("panel_id") != panel_id:
        revision = {}
    if revision:
        from reportgen.rules.lung_final import revise_reference_columns

        rows = revise_reference_columns(rows, revision)
    normalized: List[Dict[str, Any]] = []
    for raw_row in rows:
        if not isinstance(raw_row, dict):
            continue
        key = str(raw_row.get("key") or "").strip()
        genes = _as_upper_gene_list(raw_row.get("genes"))
        if not key or not genes:
            continue
        row = dict(raw_row)
        row["key"] = key
        row["genes"] = genes
        normalized.append(row)
    return normalized


def load_panel_config(
    *,
    base_path: Optional[str] = None,
    panel_id: Optional[str] = None,
    config_path: Optional[str] = None,
    panel_package: Any = None,
    clinical_context: Optional[Dict[str, Any]] = None,
    template_id: str = "",
) -> PanelConfig:
    """Load a PanelConfig instance from the panel package or legacy config.

    Returns a *new* PanelConfig every call — no global mutation.
    Falls back to defaults when the config file is missing or invalid.
    """
    # A supplied PanelPackage is the authoritative identity/path source.  This
    # keeps direct callers safe even when they omit the redundant ``panel_id``
    # and ``panel_config_path`` arguments; otherwise the legacy resolver can
    # silently fall back to crc_358_msi and leak its rules into another panel.
    if panel_package is not None:
        if not str(panel_id or "").strip():
            panel_id = str(getattr(panel_package, "panel_id", "") or "").strip()
        if not str(config_path or "").strip():
            try:
                config_path = str(panel_package.resolve_rule_file("panel_rules"))
            except (KeyError, OSError, ValueError):
                config_path = None

    isolated = panel_id not in (None, "", "crc_358_msi", "crc_301_msi", "crc_358", "crc_301")
    if isolated and panel_package is not None:
        if panel_id != panel_package.panel_id or not config_path or not Path(config_path).is_file():
            raise ValueError("缺少本项目规则文件或项目不一致")
        if Path(config_path).resolve() != panel_package.resolve_rule_file("panel_rules").resolve():
            raise ValueError("规则文件不属于当前项目")
    cfg_path = _resolve_config_path(
        base_path,
        panel_id=panel_id,
        config_path=config_path,
    )
    if cfg_path is None:
        if isolated:
            raise ValueError("未找到本项目的规则文件")
        return PanelConfig()

    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except Exception:
        if isolated:
            raise
        return PanelConfig()

    if not isinstance(raw, dict) or not raw:
        if isolated:
            raise ValueError("项目规则为空或格式无效")
        return PanelConfig()

    def as_gene_set(key: str, default_set: Set[str]) -> Set[str]:
        if isolated:
            default_set = set()
        if key not in raw:
            return default_set
        value = raw.get(key)
        if value is None:
            return default_set
        if isinstance(value, (list, tuple, set)):
            return {str(x).strip().upper() for x in value if str(x).strip()}
        return default_set

    panel_display = None
    if "panel_display_genes" in raw and raw.get("panel_display_genes") is not None:
        value = raw.get("panel_display_genes")
        if isinstance(value, list):
            items: List[Dict[str, str]] = []
            for row in value:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or "").strip()
                if not name:
                    continue
                items.append(
                    {
                        "name": str(name).strip().upper(),
                        "transcript": str(row.get("transcript") or "").strip(),
                        "chromosome": str(row.get("chromosome") or "").strip(),
                    }
                )
            panel_display = items

    def as_dict_list(key: str) -> List[Dict[str, Any]]:
        value = raw.get(key)
        if not isinstance(value, list):
            return []
        return [dict(row) for row in value if isinstance(row, dict)]

    guideline_rule = _load_guideline_tables_rule(
        base_path=base_path,
        panel_id=panel_id,
        config_path=cfg_path,
    )
    nccn_rows = _normalize_nccn_result_rows(guideline_rule)
    lung_guideline_drug_rows = _normalize_lung_guideline_drug_rows(
        guideline_rule, panel_id=panel_id, template_id=template_id
    )
    drugs_rule = _load_drugs_rule(
        base_path=base_path,
        panel_id=panel_id,
        config_path=cfg_path,
    )
    drug_rules_config = (
        drugs_rule.get("drug_rules")
        if isinstance(drugs_rule.get("drug_rules"), dict)
        else {}
    )
    approved_drug_rows = _normalize_approved_drug_rows(drugs_rule)
    targeted_drug_rules = load_targeted_drug_rule_context(
        panel_package,
        clinical_context=clinical_context,
    )
    reviewed_variant_overrides = as_dict_list("reviewed_variant_overrides")
    blocked_reviewed_variant_overrides: List[Dict[str, Any]] = []
    if targeted_drug_rules is not None:
        reviewed_variant_overrides = (
            [
                dict(row)
                for row in targeted_drug_rules.get(
                    "reviewed_variant_overrides", []
                )
                if isinstance(row, dict)
            ]
            if targeted_drug_rules.get("enabled")
            else []
        )
        blocked_reviewed_variant_overrides = (
            [
                dict(row)
                for row in targeted_drug_rules.get(
                    "blocked_reviewed_variant_overrides", []
                )
                if isinstance(row, dict)
            ]
            if targeted_drug_rules.get("enabled")
            else []
        )
        if not targeted_drug_rules.get("approved_drug_rows_enabled", False):
            approved_drug_rows = []
        elif not (
            isinstance(drugs_rule, dict) and "approved_drug_rows" in drugs_rule
        ):
            approved_drug_rows = as_dict_list("crc_approved_drugs")
    biomarkers_rule = _load_biomarkers_rule(
        base_path=base_path,
        panel_id=panel_id,
        config_path=cfg_path,
    )
    immune_tables = _extract_immune_gene_tables(biomarkers_rule)
    immune_gene_sets = _normalize_immune_gene_sets(immune_tables)
    immune_positive_rows = _normalize_immune_rows(immune_tables, "positive")
    immune_negative_rows = _normalize_immune_rows(immune_tables, "negative")
    immune_hyperprogression_rows = _normalize_immune_rows(
        immune_tables,
        "hyperprogression",
    )
    variant_filter = raw.get("variant_filter")
    if not isinstance(variant_filter, dict):
        variant_filter = {}
    variant_filter_columns = [
        str(value).strip()
        for value in variant_filter.get("columns") or []
        if str(value).strip()
    ] or ([] if isolated else ["ExistInsmall358", "ExistInsmall301"])
    variant_filter_values = [
        str(value).strip()
        for value in variant_filter.get("allowed_values") or []
        if str(value).strip()
    ] or ["1"]

    important_gene_key = (
        "important_genes" if "important_genes" in raw else "crc_important_genes"
    )
    declared_immune_categories = {
        category
        for category in ("positive", "negative", "hyperprogression")
        if isinstance(immune_tables.get(category), dict)
    }
    guideline_tables = (
        guideline_rule.get("guideline_tables")
        if isinstance(guideline_rule.get("guideline_tables"), dict)
        else {}
    )
    nccn_rule_declared = isinstance(guideline_tables.get("nccn_results"), dict)
    chemotherapy_rule = guideline_tables.get("chemotherapy")
    chemotherapy_module_enabled = True
    if isinstance(chemotherapy_rule, dict) and "enabled" in chemotherapy_rule:
        chemotherapy_module_enabled = bool(chemotherapy_rule.get("enabled"))

    pc = PanelConfig(
        class_i_genes=as_gene_set("class_i_genes", set(_DEFAULT_CLASS_I_GENES)),
        class_ii_genes=as_gene_set("class_ii_genes", set(_DEFAULT_CLASS_II_GENES)),
        crc_important_genes=as_gene_set(
            important_gene_key, set(_DEFAULT_CRC_IMPORTANT_GENES)
        ),
        use_crc_defaults=not isolated,
        variant_filter_columns=variant_filter_columns,
        variant_filter_values=variant_filter_values,
        immune_positive_genes=(
            immune_gene_sets.get("positive", set())
            if "positive" in declared_immune_categories
            else as_gene_set(
                "immune_positive_genes", set(_DEFAULT_IMMUNE_POSITIVE_GENES)
            )
        ),
        immune_negative_genes=(
            immune_gene_sets.get("negative", set())
            if "negative" in declared_immune_categories
            else as_gene_set(
                "immune_negative_genes", set(_DEFAULT_IMMUNE_NEGATIVE_GENES)
            )
        ),
        immune_hyperprogression_genes=(
            immune_gene_sets.get("hyperprogression", set())
            if "hyperprogression" in declared_immune_categories
            else as_gene_set(
                "immune_hyperprogression_genes",
                set(_DEFAULT_IMMUNE_HYPERPROGRESSION_GENES),
            )
        ),
        immune_positive_rows=(
            immune_positive_rows
            if "positive" in declared_immune_categories
            else [] if isolated else [dict(x) for x in _DEFAULT_IMMUNE_POSITIVE_ROWS]
        ),
        immune_negative_rows=(
            immune_negative_rows
            if "negative" in declared_immune_categories
            else [] if isolated else [dict(x) for x in _DEFAULT_IMMUNE_NEGATIVE_ROWS]
        ),
        immune_hyperprogression_rows=(
            immune_hyperprogression_rows
            if "hyperprogression" in declared_immune_categories
            else [] if isolated else [dict(x) for x in _DEFAULT_IMMUNE_HYPERPROGRESSION_ROWS]
        ),
        declared_immune_categories=set(declared_immune_categories),
        immune_module_enabled=bool(immune_tables.get("enabled", True)),
        chemotherapy_module_enabled=chemotherapy_module_enabled,
        reviewed_variant_overrides=reviewed_variant_overrides,
        blocked_reviewed_variant_overrides=blocked_reviewed_variant_overrides,
        drug_display_max_items=(
            None
            if bool(drug_rules_config.get("show_all_in_part2", False))
            else int(drug_rules_config.get("max_items_in_part2", 5))
        ),
        approved_drug_rows=(
            approved_drug_rows
            if targeted_drug_rules is not None
            else approved_drug_rows or as_dict_list("crc_approved_drugs")
        ),
        approved_drug_rows_display_mode=normalize_display_mode(
            drug_rules_config.get("approved_drug_rows_display_mode")
        ),
        nccn_result_rows=(
            nccn_rows
            if nccn_rule_declared
            else [] if isolated else [dict(x) for x in _DEFAULT_NCCN_RESULT_ROWS]
        ),
        lung_guideline_drug_rows=lung_guideline_drug_rows,
        chemotherapy_rule=(
            dict(chemotherapy_rule)
            if isinstance(chemotherapy_rule, dict)
            else {}
        ),
    )
    if panel_display is not None or isolated:
        pc.panel_display_genes = panel_display or []
    return pc


# Lazy default singleton
_default_panel_config: Optional[PanelConfig] = None
_default_panel_config_base_path: Optional[str] = None


def get_default_panel_config(
    base_path: Optional[str] = None,
    *,
    panel_id: Optional[str] = None,
    config_path: Optional[str] = None,
) -> PanelConfig:
    """Return a lazily-initialised default PanelConfig.

    Reloads if *base_path* changes from the previously cached value.
    """
    global _default_panel_config, _default_panel_config_base_path
    cache_key = "|".join(str(x or "") for x in (base_path, panel_id, config_path))
    if _default_panel_config is None or cache_key != _default_panel_config_base_path:
        _default_panel_config = load_panel_config(
            base_path=base_path,
            panel_id=panel_id,
            config_path=config_path,
        )
        _default_panel_config_base_path = cache_key
    return _default_panel_config


# ---------------------------------------------------------------------------
# Backward-compatible module-level globals (synced from PanelConfig)
# ---------------------------------------------------------------------------
# Kept so that any external code reading ``bridge.CLASS_I_GENES`` still works.

CLASS_I_GENES = set(_DEFAULT_CLASS_I_GENES)
CLASS_II_GENES = set(_DEFAULT_CLASS_II_GENES)
CRC_IMPORTANT_GENES = set(_DEFAULT_CRC_IMPORTANT_GENES)
IMMUNE_POSITIVE_GENES = set(_DEFAULT_IMMUNE_POSITIVE_GENES)
IMMUNE_NEGATIVE_GENES = set(_DEFAULT_IMMUNE_NEGATIVE_GENES)
IMMUNE_HYPERPROGRESSION_GENES = set(_DEFAULT_IMMUNE_HYPERPROGRESSION_GENES)
ALL_IMMUNE_GENES = (
    IMMUNE_POSITIVE_GENES | IMMUNE_NEGATIVE_GENES | IMMUNE_HYPERPROGRESSION_GENES
)
PANEL_DISPLAY_GENES = [dict(x) for x in _DEFAULT_PANEL_DISPLAY_GENES]

_LOADED_CRC_358_CONFIG_PATH: Optional[Path] = None


def _sync_globals_from_config(pc: PanelConfig) -> None:
    """Sync module-level globals from a PanelConfig (backward compat)."""
    global CLASS_I_GENES, CLASS_II_GENES, CRC_IMPORTANT_GENES
    global IMMUNE_POSITIVE_GENES, IMMUNE_NEGATIVE_GENES, IMMUNE_HYPERPROGRESSION_GENES
    global ALL_IMMUNE_GENES, PANEL_DISPLAY_GENES
    CLASS_I_GENES = pc.class_i_genes
    CLASS_II_GENES = pc.class_ii_genes
    CRC_IMPORTANT_GENES = pc.crc_important_genes
    IMMUNE_POSITIVE_GENES = pc.immune_positive_genes
    IMMUNE_NEGATIVE_GENES = pc.immune_negative_genes
    IMMUNE_HYPERPROGRESSION_GENES = pc.immune_hyperprogression_genes
    ALL_IMMUNE_GENES = pc.all_immune_genes
    PANEL_DISPLAY_GENES = pc.panel_display_genes


def load_crc_358_panel_config(*, base_path: Optional[str] = None) -> Optional[Path]:
    """Legacy wrapper: load config and sync to module globals.

    Kept for backward compatibility. Prefer ``load_panel_config()`` for new code.
    """
    global _LOADED_CRC_358_CONFIG_PATH, _default_panel_config

    cfg_path = _resolve_config_path(base_path, panel_id="crc_358_msi")
    if cfg_path is None:
        return None
    if _LOADED_CRC_358_CONFIG_PATH == cfg_path:
        return cfg_path

    pc = load_panel_config(base_path=base_path, panel_id="crc_358_msi")
    _sync_globals_from_config(pc)
    _default_panel_config = pc
    _LOADED_CRC_358_CONFIG_PATH = cfg_path
    return cfg_path

EXPLICIT_GENE_CLASS_LABELS = {"Ⅰ类", "Ⅱ类", "Ⅲ类"}
EXPLICIT_GENE_CLASS_ALIASES = {
    "1类": "Ⅰ类",
    "I类": "Ⅰ类",
    "一类": "Ⅰ类",
    "2类": "Ⅱ类",
    "II类": "Ⅱ类",
    "二类": "Ⅱ类",
    "3类": "Ⅲ类",
    "III类": "Ⅲ类",
    "三类": "Ⅲ类",
}

# Mutation type translation
MUTATION_TYPE_MAP = {
    "Missense": "错义突变",
    "Nonsense": "无义突变",
    "CDS-indel": "移码突变",
    "Frameshift": "移码突变",
    "Splice-5": "剪接突变",
    "Splice-3": "剪接突变",
    "Splice": "剪接突变",
    "Inframe": "框内突变",
    "Stop_gain": "无义突变",
    "Stop_loss": "终止密码子丢失",
}

def _explicit_gene_class(value: Any) -> str:
    """Return the reviewed I/II/III label from a raw class cell, if present."""
    val = _norm_text(value).replace(" ", "")
    if val in EXPLICIT_GENE_CLASS_LABELS:
        return val
    return EXPLICIT_GENE_CLASS_ALIASES.get(val.upper(), "")


def _has_explicit_gene_class_labels(
    rows: List[Dict[str, Any]],
    class_column: str = "ExistIn552",
) -> bool:
    """Whether this sheet contains reviewed Chinese class labels.

    Some legacy workbooks use numeric 1/0 in ``ExistIn552`` as panel-membership
    flags. Once any row contains an explicit I/II/III label, numeric values in
    that same column must be treated as non-reviewed flags, not as classes.
    """
    return any(_explicit_gene_class(row.get(class_column)) for row in rows)


def _get_gene_class(
    gene: str,
    exist_in_552: Any,
    panel_config: Optional[PanelConfig] = None,
    *,
    allow_gene_fallback: bool = True,
) -> str:
    """
    Determine gene class based on gene name and ExistIn552 value.

    Args:
        gene: Gene symbol
        exist_in_552: ExistIn552 column value (1, 0, or Chinese labels)
        allow_gene_fallback: For legacy numeric-only workbooks, infer I/II/III
            from the panel config. For reviewed workbooks with explicit labels,
            set False so numeric 1 remains only a panel-membership flag.

    Returns:
        Gene class string: "Ⅰ类", "Ⅱ类", "Ⅲ类", or "" when no reviewed class
        can be resolved.
    """
    if panel_config is None:
        panel_config = get_default_panel_config()

    val = _norm_text(exist_in_552)
    explicit_class = _explicit_gene_class(val)
    if explicit_class:
        return explicit_class
    if val in ("0", "0.0", "False", "false"):
        return ""
    if not allow_gene_fallback:
        return ""

    # Legacy fallback: old workbooks used numeric flags, so derive class from
    # reviewed panel config rather than from a patient-specific value.
    gene_upper = gene.upper()
    if gene_upper in panel_config.class_i_genes:
        return "Ⅰ类"
    if gene_upper in panel_config.class_ii_genes:
        return "Ⅱ类"

    # Numeric legacy rows that are panel members but not in I/II config remain
    # III class; reviewed mixed-label sheets are handled by allow_gene_fallback.
    return "Ⅲ类"


def _get_mutation_type(function: Any) -> str:
    """Translate mutation function to Chinese (legacy fallback)."""
    func = _norm_text(function)
    return MUTATION_TYPE_MAP.get(func, func or "")


def _extract_exon(exin_id: Any) -> str:
    """Extract exon number from ExIn_ID (e.g., 'EX16' -> '16')."""
    s = _norm_text(exin_id)
    if not s:
        return ""
    match = re.search(r"(?i)(?:EX|EXON|IN)(\d+)", s)
    return match.group(1) if match else s


def _extract_chromosome(chr_val: Any) -> str:
    """Extract chromosome number (remove 'chr' prefix)."""
    s = _norm_text(chr_val)
    if not s:
        return ""
    return re.sub(r"(?i)^chr", "", s).strip()


def _format_frequency(freq: Any) -> str:
    """Format frequency value."""
    val = _norm_text(freq)
    if not val:
        return "--"
    try:
        number = float(val)
        if number.is_integer():
            return str(int(number))
        return f"{number:.2f}"
    except (ValueError, TypeError):
        return val


def _frequency_value(value: Any) -> float:
    text = _norm_text(value).replace("%", "").strip()
    try:
        return float(text)
    except (TypeError, ValueError):
        return float("-inf")


def _sort_variants_by_grouped_vaf(
    variants: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Sort variant views by a stable gene-grouped VAF policy.

    Genes are ordered by their highest VAF; variants within a gene are ordered
    by VAF. This preserves adjacent same-gene rows for Word cell merging and
    keeps the Part 2 tables, Part 3 narrative and references on one shared
    ordering contract.
    """
    rows = list(variants)
    gene_max: Dict[str, float] = {}
    gene_first: Dict[str, int] = {}
    for index, row in enumerate(rows):
        gene = _norm_text(row.get("gene") or row.get("Gene")).upper()
        value = _frequency_value(
            row.get("frequency")
            or row.get("af_pct")
            or row.get("af")
            or row.get("Freq(%)")
            or row.get("AF")
        )
        gene_first.setdefault(gene, index)
        gene_max[gene] = max(gene_max.get(gene, float("-inf")), value)
    return sorted(
        rows,
        key=lambda row: (
            -gene_max.get(
                _norm_text(row.get("gene") or row.get("Gene")).upper(),
                float("-inf"),
            ),
            gene_first.get(
                _norm_text(row.get("gene") or row.get("Gene")).upper(),
                len(rows),
            ),
            -_frequency_value(
                row.get("frequency")
                or row.get("af_pct")
                or row.get("af")
                or row.get("Freq(%)")
                or row.get("AF")
            ),
        ),
    )


def _sort_variants_by_vaf_desc(
    variants: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Sort variants by VAF descending, stably across all genes.

    Kept as a narrow utility for consumers that explicitly require global VAF
    order. CRC358 report sections use ``_sort_variants_by_grouped_vaf`` so the
    same gene is not split into multiple narrative blocks.
    """
    rows = list(variants)
    return [
        row
        for _index, row in sorted(
            enumerate(rows),
            key=lambda item: (
                -_frequency_value(
                    item[1].get("frequency")
                    or item[1].get("af_pct")
                    or item[1].get("af")
                    or item[1].get("Freq(%)")
                    or item[1].get("AF")
                ),
                item[0],
            ),
        )
    ]


def _row_variant_identity(row: Dict[str, Any]) -> Tuple[str, str, str]:
    gene = _norm_text(row.get("gene") or row.get("Gene")).upper()
    c_hgvs = _norm_text(row.get("cHGVS") or row.get("c_hgvs"))
    p_hgvs = _norm_text(row.get("pHGVS") or row.get("p_hgvs"))
    locus = _norm_text(row.get("locus") or row.get("variant_site"))
    if not c_hgvs and locus:
        match = re.search(r"c\.[^,，\s]+", locus, flags=re.IGNORECASE)
        c_hgvs = match.group(0) if match else ""
    if not p_hgvs and locus:
        match = re.search(r"p\.[^,，\s]+", locus, flags=re.IGNORECASE)
        p_hgvs = match.group(0) if match else ""
    return gene, c_hgvs.upper(), p_hgvs.upper()


def _sort_rows_by_variant_order(
    rows: List[Dict[str, Any]], source_variants: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Reapply the canonical variant order after reviewed rows are patched."""
    source = _sort_variants_by_grouped_vaf(source_variants)
    exact_order = {
        _row_variant_identity(row): index for index, row in enumerate(source)
    }
    gene_order: Dict[str, int] = {}
    for index, row in enumerate(source):
        gene_order.setdefault(_row_variant_identity(row)[0], index)
    decorated = []
    for index, row in enumerate(rows):
        identity = _row_variant_identity(row)
        rank = exact_order.get(identity, gene_order.get(identity[0], len(source)))
        decorated.append((rank, index, row))
    return [row for _, _, row in sorted(decorated, key=lambda item: item[:2])]


def _normalize_report_hgvs_display(report_data: ReportData) -> None:
    """Canonicalize HGVS display only after all raw-value rule matching ends."""

    def transform(value: Any) -> Any:
        if isinstance(value, str):
            return normalize_c_hgvs_display_text(value)
        if isinstance(value, list):
            return [transform(item) for item in value]
        if isinstance(value, dict):
            return {key: transform(item) for key, item in value.items()}
        return value

    report_data.context = transform(report_data.context)


def _as_text_list(value: Any) -> List[str]:
    """Normalize YAML scalar/list values to a list of non-empty strings."""
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


def _join_text_value(value: Any) -> str:
    return "\n".join(_as_text_list(value))


def _variant_level_aliases(value: Any) -> Set[str]:
    text = _norm_text(value).upper().replace(" ", "")
    if not text:
        return set()
    if text in {"1", "I", "Ⅰ", "一类", "1类", "I类", "Ⅰ类"}:
        return {"Ⅰ类", "1类", "I类", "一类"}
    if text in {"2", "II", "Ⅱ", "二类", "2类", "II类", "Ⅱ类"}:
        return {"Ⅱ类", "2类", "II类", "二类"}
    if text in {"3", "III", "Ⅲ", "三类", "3类", "III类", "Ⅲ类"}:
        return {"Ⅲ类", "3类", "III类", "三类"}
    return {text}


def _variant_level_matches(candidate: Any, allowed_values: List[str]) -> bool:
    candidate_aliases = _variant_level_aliases(candidate)
    if not candidate_aliases:
        return False
    for allowed in allowed_values:
        if candidate_aliases & _variant_level_aliases(allowed):
            return True
    return False


def _variant_filter_value_matches(
    candidate: Any,
    allowed_values: List[str],
) -> bool:
    """Match membership flags without conflating numeric ``1`` with class I.

    CRC workbooks use numeric 1 in dedicated membership columns, while the
    lung588 source uses reviewed I/II/III labels in ``ExistIn552``. These are
    distinct contracts and must be evaluated explicitly.
    """
    raw = "1" if candidate is True else str(candidate or "").strip()
    if raw in {str(value).strip() for value in allowed_values}:
        return True
    candidate_class = _explicit_gene_class(raw)
    if not candidate_class:
        return False
    allowed_classes = {
        resolved
        for value in allowed_values
        if (resolved := _explicit_gene_class(value))
    }
    return candidate_class in allowed_classes


def _override_gene_values(override: Dict[str, Any]) -> Set[str]:
    values = _as_text_list(override.get("gene") or override.get("genes"))
    return {value.upper() for value in values}


def _variant_override_matches(
    override: Dict[str, Any],
    gene: str,
    c_hgvs: str = "",
    p_hgvs: str = "",
    locus: str = "",
    gene_class: str = "",
    transcript: str = "",
    hgvs_mode: str = "any",
) -> bool:
    """Match a variant row against a reviewed YAML override rule."""
    gene_norm = _norm_text(gene).upper()
    if not gene_norm:
        return False

    override_genes = _override_gene_values(override)
    if override_genes and gene_norm not in override_genes:
        return False
    if not reviewed_variant_transcript_matches(override, transcript):
        return False

    level_values = _as_text_list(
        override.get("variant_level")
        or override.get("variant_levels")
        or override.get("level")
        or override.get("levels")
    )
    if level_values and not _variant_level_matches(gene_class, level_values):
        return False

    c_values = set(_as_text_list(override.get("c_hgvs") or override.get("cHGVS")))
    p_values = set(_as_text_list(override.get("p_hgvs") or override.get("pHGVS")))
    c_norm = _norm_text(c_hgvs)
    p_norm = _norm_text(p_hgvs)
    locus_norm = _norm_text(locus)
    if locus_norm and not c_norm:
        match = re.search(r"c\.[^,，\s]+", locus_norm, flags=re.IGNORECASE)
        c_norm = match.group(0) if match else ""
    if locus_norm and not p_norm:
        match = re.search(r"p\.[^,，\s]+", locus_norm, flags=re.IGNORECASE)
        p_norm = match.group(0) if match else ""

    # The locus is a fallback for a missing HGVS field, never a substring
    # override. A shorter deletion or protein token can prefix another event.
    # 报告组 12-24：p. 对上优先，其次 c.（转录本仍须一致）。
    if not reviewed_variant_hgvs_matches(c_values, p_values, c_norm, p_norm, hgvs_mode):
        return False

    applicability = _norm_text(
        override.get("applicability") or override.get("applies_to")
    ).lower()
    if applicability in {"loss_of_function", "lof", "truncating"}:
        is_lof = bool(
            re.search(r"(?:\*|fs)", p_norm, re.I)
            or re.search(r"c\.\d+[+-]\d+", c_norm)
        )
        if not is_lof:
            return False

    return bool(c_values or p_values or override_genes)


def _find_reviewed_variant_override(
    panel_config: PanelConfig,
    gene: str,
    c_hgvs: str = "",
    p_hgvs: str = "",
    locus: str = "",
    gene_class: str = "",
    transcript: str = "",
) -> Optional[Dict[str, Any]]:
    selected, blocked = _select_reviewed_variant_override(
        panel_config,
        gene,
        c_hgvs,
        p_hgvs,
        locus,
        gene_class=gene_class,
        transcript=transcript,
    )
    return None if blocked else selected


def _select_reviewed_variant_override(
    panel_config: PanelConfig,
    gene: str,
    c_hgvs: str = "",
    p_hgvs: str = "",
    locus: str = "",
    gene_class: str = "",
    transcript: str = "",
) -> Tuple[Optional[Dict[str, Any]], bool]:
    return select_reviewed_variant_rule_by_hgvs(
        panel_config.reviewed_variant_overrides,
        panel_config.blocked_reviewed_variant_overrides,
        matches=lambda override, mode: _variant_override_matches(
            override,
            gene,
            c_hgvs,
            p_hgvs,
            locus,
            gene_class=gene_class,
            transcript=transcript,
            hgvs_mode=mode,
        ),
    )


def _drugs_from_override(override: Optional[Dict[str, Any]]) -> Tuple[str, str]:
    if not override:
        return "", ""
    benefit = _join_text_value(override.get("benefit_drugs"))
    caution = _join_text_value(override.get("caution_drugs"))
    notices = [
        str(override.get(key) or "").strip()
        for key in (
            "_clinical_context_display_notice",
            "_review_status_display_notice",
        )
        if str(override.get(key) or "").strip()
    ]
    if notices:
        suffix = "\n".join(f"【{notice}】" for notice in dict.fromkeys(notices))
        if benefit and benefit != "--":
            benefit = f"{benefit}\n{suffix}"
        elif caution and caution != "--":
            caution = f"{caution}\n{suffix}"
    return benefit, caution


def _research_drugs_from_override(override: Optional[Dict[str, Any]]) -> str:
    """Return research-only candidates from the matched reviewed rule."""
    if not override:
        return ""
    return _join_text_value(override.get("research_drugs"))


def _compact_drug_display_value(
    value: Any, *, max_items: Optional[int] = DRUG_DISPLAY_MAX_ITEMS
) -> str:
    """Compact drug names without hiding governed review/context notices."""
    if value is None:
        return ""
    if isinstance(value, (list, tuple, set)):
        items = [_norm_text(item) for item in value if _norm_text(item)]
    else:
        # norm_text() intentionally collapses generic missing-value markers,
        # including "--", to an empty string. Drug tables use "--" as an
        # explicit reviewed conclusion (no eligible benefit/caution drug), so
        # preserve it before applying the generic normalizer.
        raw_text = str(value).strip()
        if raw_text in {"-", "--", "—"}:
            return raw_text
        text = _norm_text(value)
        if not text:
            return text
        items = [line.strip() for line in text.splitlines() if line.strip()]
    notices = [
        item for item in items if re.fullmatch(r"【[^【】]+】", item.strip())
    ]
    drug_items = [item for item in items if item not in notices]
    if max_items is None or max_items <= 0 or len(drug_items) <= max_items:
        return "\n".join([*drug_items, *notices])
    omitted = len(drug_items) - max_items
    return "\n".join(
        [*drug_items[:max_items], f"另{omitted}项详见第三部分", *notices]
    )


def _compact_drug_display_tables(
    report_data: ReportData,
    *,
    max_items: Optional[int] = DRUG_DISPLAY_MAX_ITEMS,
    blank_repeated_gene: bool = False,
) -> None:
    """Compact long drug lists in Word summary tables without losing full values.

    The generated Word tables in Part 2 have narrow drug columns. Very long
    reviewed lists, such as ERBB2, make the row visually unreadable. Keep the
    complete list in *_full fields for structured summaries/audit, and render a
    concise display value in the Word-facing columns.
    """
    for table_name in ("variants_2_1", "targeted_drug_tips"):
        rows = list(report_data.get_table(table_name) or [])
        if not rows:
            continue
        changed = False
        previous_gene = ""
        for row in rows:
            if table_name == "targeted_drug_tips" and blank_repeated_gene:
                gene = str(row.get("gene") or "").strip()
                gene_display = "" if gene and gene == previous_gene else gene
                if row.get("gene_display") != gene_display:
                    row["gene_display"] = gene_display
                    changed = True
                if gene:
                    previous_gene = gene
            for field_name in ("benefit_drugs", "caution_drugs"):
                value = row.get(field_name)
                if value is None:
                    continue
                full_field = f"{field_name}_full"
                if full_field not in row:
                    row[full_field] = value
                compacted = _compact_drug_display_value(value, max_items=max_items)
                if compacted != value:
                    row[field_name] = compacted
                    changed = True
        if changed:
            report_data.set_table(table_name, rows)


def _invoke_variant_drug_lookup(
    callback: Callable[..., Tuple[str, str]],
    gene: str,
    c_hgvs: str,
    p_hgvs: str,
    gene_class: str,
    transcript: str,
) -> Tuple[str, str]:
    """Call new transcript-aware or legacy four-argument lookup callbacks."""

    try:
        parameters = inspect.signature(callback).parameters
    except (TypeError, ValueError):
        parameters = {}
    transcript_parameter = parameters.get("transcript")
    if transcript_parameter is not None:
        if transcript_parameter.kind is inspect.Parameter.POSITIONAL_ONLY:
            return callback(gene, c_hgvs, p_hgvs, gene_class, transcript)
        return callback(
            gene,
            c_hgvs,
            p_hgvs,
            gene_class,
            transcript=transcript,
        )
    if any(
        parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters.values()
    ):
        return callback(
            gene,
            c_hgvs,
            p_hgvs,
            gene_class,
            transcript=transcript,
        )
    if any(
        parameter.kind is inspect.Parameter.VAR_POSITIONAL
        for parameter in parameters.values()
    ):
        return callback(gene, c_hgvs, p_hgvs, gene_class, transcript)
    return callback(gene, c_hgvs, p_hgvs, gene_class)


def build_variants_for_template(
    excel_data: ExcelDataSource,
    filter_column: str = "ExistInsmall358",
    filter_class_i_ii_only: bool = True,
    important_genes_only: bool = True,
    drug_lookup: Optional[Callable[..., Tuple[str, str]]] = None,
    panel_config: Optional[PanelConfig] = None,
) -> List[Dict[str, str]]:
    """
    Build variants table matching the Jinja2 template format.

    Columns: gene, transcript, chromosome, exon, cHGVS, pHGVS,
             mutation_type, frequency, gene_class, clinical_significance,
             benefit_drugs, caution_drugs

    Args:
        excel_data: Parsed Excel data
        filter_column: Column to filter by (default: ExistInsmall358)
        filter_class_i_ii_only: If True, only include Ⅰ类 and Ⅱ类 (批注#3)
        important_genes_only: If True, only include genes in CRC_IMPORTANT_GENES
        drug_lookup: Optional callable to lookup (benefit_drugs, caution_drugs) by
            (gene, c_hgvs, p_hgvs, gene_class).

    Returns:
        List of variant dictionaries
    """
    if panel_config is None:
        panel_config = get_default_panel_config()

    variations = excel_data.get_table_data("Variations") or []
    allow_gene_fallback = not _has_explicit_gene_class_labels(variations)
    variants = []

    for row in variations:
        # Filter: only include variants in the active panel contract.
        filter_val = row.get(filter_column)
        if not _variant_filter_value_matches(
            filter_val,
            panel_config.variant_filter_values,
        ):
            continue

        gene = _norm_text(row.get("Gene_Symbol") or row.get("Gene"))
        if not gene:
            continue

        # 验证cHGVS格式：必须以"c."开头才是真正的变异
        c_hgvs = _norm_text(row.get("cHGVS"))
        if not c_hgvs or not c_hgvs.startswith("c."):
            continue  # 跳过非变异行（如注释、参考数据等）

        # 批注#3: 只显示重要基因列表中的基因
        if important_genes_only and gene.upper() not in panel_config.crc_important_genes:
            continue

        # Get gene class
        gene_class = _get_gene_class(
            gene,
            row.get("ExistIn552"),
            panel_config=panel_config,
            allow_gene_fallback=allow_gene_fallback,
        )
        if not gene_class:
            continue

        # 批注#3: 只显示Ⅰ类和Ⅱ类基因
        if filter_class_i_ii_only and gene_class == "Ⅲ类":
            continue

        # Get pHGVS notation (cHGVS already extracted above)
        p_hgvs = _norm_text(row.get("pHGVS_S") or row.get("pHGVS_A"))
        if not p_hgvs or p_hgvs == "*":
            p_hgvs = "--"
        transcript = _norm_text(row.get("Transcript"))
        reviewed_override, reviewed_override_blocked = (
            _select_reviewed_variant_override(
                panel_config,
                gene,
                c_hgvs,
                "" if p_hgvs in {"--", "*"} else p_hgvs,
                gene_class=gene_class,
                transcript=transcript,
            )
        )
        active_reviewed_override = (
            None if reviewed_override_blocked else reviewed_override
        )

        # Get clinical significance. Missing CLNSIG is not evidence of pathogenicity;
        # keep it explicit so downstream drug/immune summaries do not overstate it.
        clnsig = _norm_text(row.get("CLNSIG"))
        if clnsig and clnsig not in ("*", "-"):
            clinical_significance = clnsig
        else:
            clinical_significance = "临床意义未明"
        if active_reviewed_override:
            clinical_significance = (
                _norm_text(
                    active_reviewed_override.get("clinical_significance")
                )
                or clinical_significance
            )

        # Get drug associations (批注#5：来自自建数据库/既往报告口径)
        benefit_drugs = "--"
        caution_drugs = "--"
        if (
            drug_lookup is not None
            and gene_class in {"Ⅰ类", "Ⅱ类"}
            and not reviewed_override_blocked
        ):
            try:
                p_for_lookup = "" if p_hgvs in {"--", "*"} else p_hgvs
                benefit_drugs, caution_drugs = _invoke_variant_drug_lookup(
                    drug_lookup,
                    gene,
                    c_hgvs,
                    p_for_lookup,
                    gene_class,
                    transcript,
                )
            except Exception:
                benefit_drugs, caution_drugs = "--", "--"
        else:
            drug = _norm_text(row.get("Drug"))
            benefit_drugs = drug if drug and drug not in ("*", "-") else "--"
            caution_drugs = "--"
        override_benefit, override_caution = _drugs_from_override(
            active_reviewed_override
        )
        research_drugs = _research_drugs_from_override(
            active_reviewed_override
        )
        if reviewed_override_blocked:
            benefit_drugs = "--"
            caution_drugs = "--"
            research_drugs = "--"
        elif override_benefit or override_caution:
            benefit_drugs = override_benefit or "--"
            caution_drugs = override_caution or "--"

        variant = {
            "gene": gene,
            "transcript": transcript,
            "chromosome": _extract_chromosome(row.get("Chr")),
            "exon": _extract_exon(row.get("ExIn_ID")),
            "cHGVS": c_hgvs,
            "pHGVS": p_hgvs,
            # 批注#16：突变类型依据 c.HGVS 的 del/dup/ins/delins 判定
            "mutation_type": infer_variant_type_cn(c_hgvs)
            or _get_mutation_type(row.get("Function"))
            or "点突变",
            "frequency": _format_frequency(row.get("Freq(%)")),
            "gene_class": gene_class,
            "clinical_significance": clinical_significance,
            "benefit_drugs": benefit_drugs,
            "caution_drugs": caution_drugs,
            # Research-only candidates are carried only when the same
            # panel/class/event rule matched this concrete variant.  Keeping
            # this marker separate prevents a Part-3 research overlay from
            # leaking into class-III or otherwise ineligible variants.
            "research_drugs": research_drugs or "--",
        }
        variants.append(variant)

    return _sort_variants_by_grouped_vaf(variants)


def build_all_variants_for_template(
    excel_data: ExcelDataSource,
    filter_column: str = "ExistInsmall358",
    drug_lookup: Optional[Callable[..., Tuple[str, str]]] = None,
    panel_config: Optional[PanelConfig] = None,
) -> List[Dict[str, str]]:
    """
    Build ALL variants table (including Ⅲ类) for summary section.

    This is used for the full variants list and summary tables that need
    to show Ⅲ类 genes with "(意义未明突变)" annotation.

    Args:
        excel_data: Parsed Excel data
        filter_column: Column to filter by (default: ExistInsmall358)

    Returns:
        List of variant dictionaries (all classes)
    """
    return build_variants_for_template(
        excel_data,
        filter_column=filter_column,
        filter_class_i_ii_only=False,
        important_genes_only=False,
        drug_lookup=drug_lookup,
        panel_config=panel_config,
    )


def build_summary_variants(
    variants: List[Dict[str, str]], add_class_iii_annotation: bool = True
) -> List[Dict[str, str]]:
    """
    Build summary variants table (simplified format for summary section).

    Columns: gene, transcript, chromosome, exon, cHGVS, pHGVS,
             mutation_type, frequency, clinical_significance,
             benefit_drugs, caution_drugs

    Args:
        variants: Full variants list
        add_class_iii_annotation: If True, add "(意义未明突变)" for Ⅲ类 (批注#19)

    Returns:
        List of summary variant dictionaries
    """
    summary_variants = []
    for v in variants:
        # 批注#19: Ⅲ类需要加上"（意义未明突变）"
        clinical_significance = v.get("clinical_significance", "临床意义未明")
        gene_class = v.get("gene_class", "")
        if add_class_iii_annotation and gene_class == "Ⅲ类":
            if "意义未明" not in clinical_significance:
                clinical_significance = f"{clinical_significance}（意义未明突变）"

        summary = {
            "gene": v["gene"],
            "transcript": v["transcript"],
            "chromosome": v["chromosome"],
            "exon": v["exon"],
            "cHGVS": v["cHGVS"],
            "pHGVS": v["pHGVS"],
            # 批注#16：突变类型依据 c.HGVS 的 del/dup/ins/delins 判定
            "mutation_type": infer_variant_type_cn(v.get("cHGVS")) or "点突变",
            "frequency": v["frequency"],
            "gene_class": gene_class,
            "clinical_significance": clinical_significance,
            "benefit_drugs": v["benefit_drugs"],
            "caution_drugs": v["caution_drugs"],
            "research_drugs": v.get("research_drugs") or "--",
        }
        summary_variants.append(summary)
    return summary_variants


def build_immune_variants(
    excel_data: ExcelDataSource,
    filter_column: str = "ExistInsmall358",
    filter_class_i_ii_only: bool = True,
    drug_lookup: Optional[Callable[..., Tuple[str, str]]] = None,
    panel_config: Optional[PanelConfig] = None,
) -> Dict[str, List[Dict[str, str]]]:
    """
    Build immune-related variants tables (批注#12).

    Separates variants into:
    - positive: 正相关基因 (IMMUNE_POSITIVE_GENES)
    - negative: 负相关基因 (IMMUNE_NEGATIVE_GENES)
    - hyperprogression: 超进展相关基因 (IMMUNE_HYPERPROGRESSION_GENES)

    Args:
        excel_data: Parsed Excel data
        filter_class_i_ii_only: If True, only include Ⅰ类 and Ⅱ类 genes

    Returns:
        Dict with 'positive', 'negative', 'hyperprogression' variant lists
    """
    if panel_config is None:
        panel_config = get_default_panel_config()

    # Get all 358 panel variants first (without class/important gene filtering)
    all_variants = build_variants_for_template(
        excel_data,
        filter_column=filter_column,
        filter_class_i_ii_only=False,
        important_genes_only=False,
        drug_lookup=drug_lookup,
        panel_config=panel_config,
    )

    positive_variants = []
    negative_variants = []
    hyperprogression_variants = []
    seen_by_group: Dict[str, Set[Tuple[str, str, str]]] = {
        "positive": set(),
        "negative": set(),
        "hyperprogression": set(),
    }

    def _variant_key(v: Dict[str, str]) -> Tuple[str, str, str]:
        return (
            str(v.get("gene") or "").upper(),
            str(v.get("cHGVS") or ""),
            str(v.get("pHGVS") or ""),
        )

    def _append_unique(group: str, v: Dict[str, str]) -> None:
        key = _variant_key(v)
        if key in seen_by_group[group]:
            return
        seen_by_group[group].add(key)
        if group == "positive":
            positive_variants.append(v)
        elif group == "negative":
            negative_variants.append(v)
        else:
            hyperprogression_variants.append(v)

    def _row_genes(row: Dict[str, Any]) -> Set[str]:
        return set(_as_upper_gene_list(row.get("genes")))

    def _special_genes(rows: List[Dict[str, Any]]) -> Set[str]:
        special: Set[str] = set()
        for row in rows:
            mode = str(row.get("mode") or "direct").strip()
            if mode in {
                "variant_pattern",
                "exact_variant",
                "exact_variant_group",
                "cnv_amp",
                "confirmed_functional_loss",
                "non_sequence_biomarker",
            }:
                special |= _row_genes(row)
        return special

    positive_special_genes = _special_genes(panel_config.immune_positive_rows)
    negative_special_genes = _special_genes(panel_config.immune_negative_rows)
    hyper_special_genes = _special_genes(panel_config.immune_hyperprogression_rows)

    def _is_immune_eligible(v: Dict[str, str]) -> bool:
        gene_class = v.get("gene_class", "")
        return not (filter_class_i_ii_only and gene_class == "Ⅲ类")

    def _prepare_immune_variant(v: Dict[str, str]) -> Dict[str, str]:
        gene_class = v.get("gene_class", "")
        clinical_sig = v.get("clinical_significance", "临床意义未明")
        if gene_class == "Ⅲ类" and "意义未明" not in clinical_sig:
            copied = v.copy()
            copied["clinical_significance"] = f"{clinical_sig}（意义未明突变）"
            return copied
        return v

    def _variant_matches_patterns(v: Dict[str, str], patterns: List[str]) -> bool:
        haystack = " ".join(
            str(v.get(key) or "") for key in ("cHGVS", "pHGVS", "exon")
        ).upper()
        return any(str(pattern or "").upper() in haystack for pattern in patterns)

    def _add_variant_pattern_rows(
        group: str,
        rows: List[Dict[str, Any]],
        variants: List[Dict[str, str]],
    ) -> None:
        for row in rows:
            if str(row.get("mode") or "direct").strip() != "variant_pattern":
                continue
            genes = _row_genes(row)
            patterns = [str(x) for x in row.get("patterns") or [] if str(x)]
            if not genes or not patterns:
                continue
            for variant in variants:
                if str(variant.get("gene") or "").upper() not in genes:
                    continue
                if not _is_immune_eligible(variant):
                    continue
                if _variant_matches_patterns(variant, patterns):
                    _append_unique(group, _prepare_immune_variant(variant))

    def _add_exact_variant_rows(
        group: str,
        rows: List[Dict[str, Any]],
        variants: List[Dict[str, str]],
    ) -> None:
        """Add only transcript/HGVS-bounded immune associations.

        Lung-panel historical display contracts are not safe as gene-level
        rules.  ``exact_variant`` keeps the reviewed event identity intact so
        another variant in ATM, PTEN or another listed gene cannot inherit the
        same immune direction.
        """

        for row in rows:
            mode = str(row.get("mode") or "direct").strip()
            if mode not in {"exact_variant", "exact_variant_group"}:
                continue
            selectors = (
                row.get("selectors")
                if mode == "exact_variant_group"
                else [row]
            )
            for selector in selectors or []:
                if not isinstance(selector, dict):
                    continue
                for variant in variants:
                    if not _is_immune_eligible(variant):
                        continue
                    if _variant_override_matches(
                        selector,
                        str(variant.get("gene") or ""),
                        str(variant.get("cHGVS") or ""),
                        str(variant.get("pHGVS") or ""),
                        str(
                            variant.get("locus")
                            or variant.get("variant_site")
                            or ""
                        ),
                        gene_class=str(variant.get("gene_class") or ""),
                        transcript=str(variant.get("transcript") or ""),
                    ):
                        _append_unique(group, _prepare_immune_variant(variant))

    def _add_cnv_amp_rows(group: str, rows: List[Dict[str, Any]]) -> None:
        cnv_data = excel_data.get_table_data("Cnv") or []
        for row in rows:
            if str(row.get("mode") or "direct").strip() != "cnv_amp":
                continue
            if row.get("cnv_review"):
                # Lung pilot CNVs remain source observations until reviewed;
                # their presence is surfaced separately, not as an immune call.
                continue
            genes = _row_genes(row)
            if not genes:
                continue
            for raw in cnv_data:
                gene = _norm_text(raw.get("Gene") or raw.get("gene")).upper()
                if gene not in genes:
                    continue
                status = source_status(raw)
                if cnv_kind(raw) != "amp":
                    continue
                _append_unique(
                    group,
                    {
                        "gene": gene,
                        "cHGVS": f"CNV:{status}",
                        "pHGVS": "",
                        "exon": "",
                        "gene_class": "CNV",
                    },
                )

    # 免疫摘要与 3.3 详表口径保持一致：仅按 Ⅰ/Ⅱ 类过滤，不再叠加 CLNSIG
    # 致病性白名单。早前的致病性二次过滤会把 CLNSIG 为空的 Ⅰ/Ⅱ 类移码变异
    # （如 PMS2 c.1273delT、ATR c.1291delA）从前面的汇总中漏掉，使汇总表的
    # 变异数少于后面 3.3 详表（报告解读反馈的问题）。详表用的是
    # _immune_eligible_variants（仅 Ⅰ/Ⅱ 类），此处与之对齐。
    for v in all_variants:
        gene = v["gene"].upper()

        # 批注#12: 只显示Ⅰ类和Ⅱ类
        if not _is_immune_eligible(v):
            continue

        v = _prepare_immune_variant(v)

        if (
            gene in panel_config.immune_positive_genes
            and gene not in positive_special_genes
        ):
            _append_unique("positive", v)
        if gene in panel_config.immune_negative_genes and gene not in negative_special_genes:
            _append_unique("negative", v)
        if (
            gene in panel_config.immune_hyperprogression_genes
            and gene not in hyper_special_genes
        ):
            _append_unique("hyperprogression", v)

    _add_variant_pattern_rows(
        "negative",
        panel_config.immune_negative_rows,
        all_variants,
    )
    _add_variant_pattern_rows(
        "hyperprogression",
        panel_config.immune_hyperprogression_rows,
        all_variants,
    )
    _add_exact_variant_rows(
        "positive",
        panel_config.immune_positive_rows,
        all_variants,
    )
    _add_exact_variant_rows(
        "negative",
        panel_config.immune_negative_rows,
        all_variants,
    )
    _add_exact_variant_rows(
        "hyperprogression",
        panel_config.immune_hyperprogression_rows,
        all_variants,
    )
    _add_cnv_amp_rows("negative", panel_config.immune_negative_rows)
    _add_cnv_amp_rows("hyperprogression", panel_config.immune_hyperprogression_rows)

    return {
        "positive": positive_variants,
        "negative": negative_variants,
        "hyperprogression": hyperprogression_variants,
    }


def build_undetected_genes(
    detected_genes: Set[str],
    panel_genes: Optional[List[Dict]] = None,
    panel_config: Optional[PanelConfig] = None,
) -> List[Dict[str, str]]:
    """
    Build undetected genes table.

    Columns: name, transcript, chromosome

    Args:
        detected_genes: Set of gene symbols that have detected variants
        panel_genes: Optional list of panel gene definitions
        panel_config: Optional PanelConfig instance

    Returns:
        List of undetected gene dictionaries
    """
    if panel_genes is None:
        if panel_config is not None:
            panel_genes = panel_config.panel_display_genes
        else:
            panel_genes = get_default_panel_config().panel_display_genes

    undetected = []
    for gene_info in panel_genes:
        if gene_info["name"] not in detected_genes:
            undetected.append(
                {
                    "name": gene_info["name"],
                    "transcript": gene_info["transcript"],
                    "chromosome": gene_info["chromosome"],
                }
            )
    return undetected


def build_msi_summary(excel_data: ExcelDataSource) -> Dict[str, str]:
    """
    Build MSI summary fields.

    Returns dict with: msi_status, msi_status_cn, msi_summary and dynamic
    narrative fields for the Word template.
    """
    # 优先使用ExcelReader已抽取的单值（Msisensor解析）
    return build_msi_fields(excel_data.single_values.get("MSI状态"))


def build_tmb_summary(excel_data: ExcelDataSource) -> Dict[str, str]:
    """
    Build TMB summary fields.

    Returns dict with: tmb_value, tmb_status, tmb_level_cn, tmb_reference, tmb_summary
    """
    return build_tmb_fields(
        excel_data.single_values.get("TMB"),
        sample_type=(
            excel_data.single_values.get("TMB样本类型")
            or excel_data.single_values.get("样本类型")
            or "组织"
        ),
    )


def format_immune_positive_result(
    variants: List[Dict[str, str]],
) -> str:
    """
    Format immune positive variants as display text.

    Format: "检出（N个）
    GENE1：cHGVS，pHGVS
    GENE2：cHGVS，pHGVS
    ..."

    If no variants, returns "未检出".
    """
    if not variants:
        return "未检出"

    count = len(variants)
    lines = [f"检出（{count}个）"]

    for v in variants:
        gene = v.get("gene", "")
        c_hgvs = v.get("cHGVS", "")
        p_hgvs = v.get("pHGVS", "")

        if p_hgvs and p_hgvs not in ("--", "*", ""):
            line = f"{gene}：{c_hgvs}，{p_hgvs}"
        else:
            line = f"{gene}：{c_hgvs}"
        lines.append(line)

    return "\n".join(lines)


def format_immune_result(
    variants: List[Dict[str, str]],
    result_type: str = "negative",
) -> str:
    """
    Format immune variants as display text.

    For negative/hyperprogression: returns "未检出" if empty,
    or formatted list of detected variants.

    Args:
        variants: List of variant dictionaries
        result_type: "negative" or "hyperprogression"

    Returns:
        Formatted string
    """
    if not variants:
        return "未检出"

    lines = [f"检出（{len(variants)}个）"]
    for v in variants:
        gene = v.get("gene", "")
        c_hgvs = v.get("cHGVS", "")
        p_hgvs = v.get("pHGVS", "")

        if p_hgvs and p_hgvs not in ("--", "*", ""):
            line = f"{gene}：{c_hgvs}，{p_hgvs}"
        else:
            line = f"{gene}：{c_hgvs}"
        lines.append(line)

    return "\n".join(lines)


def count_drug_related_variants(
    variants: List[Dict[str, str]],
) -> int:
    """
    Count variants that have drug associations.

    A variant is drug-related if benefit_drugs or caution_drugs is not empty/--
    """
    return sum(1 for variant in variants if _has_drug_association(variant))


def _has_drug_association(variant: Dict[str, Any]) -> bool:
    """Return whether a displayed variant row has a benefit/caution drug."""
    placeholders = {"", "-", "--", "—"}
    return any(
        _norm_text(variant.get(key)) not in placeholders
        for key in ("benefit_drugs", "caution_drugs")
    )


def count_targeted_or_immune_related_variants(
    targeted_variants: List[Dict[str, Any]],
    immune_variant_groups: List[List[Dict[str, Any]]],
) -> int:
    """Count the distinct variant union used by the Part 3 introduction.

    ``drug_related_count`` is intentionally the targeted-drug subset shown in
    the top summary.  The Part 3 sentence has a wider contract: variants
    related to targeted *or* immune therapy.  Count stable variant identities
    across the final targeted rows and all three immune groups so overlaps are
    included only once.
    """
    identities: Set[Tuple[str, str, str]] = set()

    def add(row: Dict[str, Any]) -> None:
        identity = _row_variant_identity(row)
        if identity[0]:
            identities.add(identity)

    for row in targeted_variants:
        if _has_drug_association(row):
            add(row)
    for group in immune_variant_groups:
        for row in group:
            add(row)
    return len(identities)


def _mark_therapy_associated_variants(
    variants: List[Dict[str, Any]],
    immune_variant_groups: List[List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Annotate Part 3 rows that are targeted- or immune-therapy related.

    Part 3 heading colour represents the wider targeted/immune union, whereas
    the legacy implementation only inspected the two targeted-drug columns.
    Copy each row before adding the semantic flag so other report tables are not
    mutated as a side effect.
    """
    immune_identities = {
        _row_variant_identity(row)
        for group in immune_variant_groups
        for row in group
        if _row_variant_identity(row)[0]
    }
    annotated: List[Dict[str, Any]] = []
    for row in variants:
        item = dict(row)
        item["has_therapy_association"] = bool(
            _has_drug_association(item)
            or _row_variant_identity(item) in immune_identities
        )
        annotated.append(item)
    return annotated


def _derived_screen_result(report_data: ReportData, value: str) -> str:
    """Missing matches in an unvalidated draft do not establish a negative assay."""
    if report_data.metadata.get("review_only") and value in {"未检出", "未检出有害变异"}:
        return "未提供（待核对）"
    return value


def _build_nccn_and_immune_fields(
    report_data: ReportData,
    all_variants: List[Dict[str, str]],
    excel_data: ExcelDataSource,
    *,
    panel_config: Optional[PanelConfig] = None,
    panel_id: str = "",
) -> None:
    """为 T[5] NCCN 检测基因表和 T[6-8] 免疫基因表生成动态填充变量。

    逻辑：遍历 all_variants，按基因+外显子/检测内容匹配，
    检出时填入 cHGVS，pHGVS；未检出时填"未检出"/"未检出有害变异"。
    """
    pc = panel_config or PanelConfig()
    nccn_rows = pc.nccn_result_rows or ([dict(x) for x in _DEFAULT_NCCN_RESULT_ROWS] if pc.use_crc_defaults else [])
    imm_pos_rows = (
        pc.immune_positive_rows
        if not pc.use_crc_defaults or "positive" in pc.declared_immune_categories
        else pc.immune_positive_rows
        or [dict(x) for x in _DEFAULT_IMMUNE_POSITIVE_ROWS]
    )
    imm_neg_rows = (
        pc.immune_negative_rows
        if not pc.use_crc_defaults or "negative" in pc.declared_immune_categories
        else pc.immune_negative_rows
        or [dict(x) for x in _DEFAULT_IMMUNE_NEGATIVE_ROWS]
    )
    imm_hyper_rows = (
        pc.immune_hyperprogression_rows
        if not pc.use_crc_defaults or "hyperprogression" in pc.declared_immune_categories
        else pc.immune_hyperprogression_rows
        or [dict(x) for x in _DEFAULT_IMMUNE_HYPERPROGRESSION_ROWS]
    )

    # 先打固定默认值，避免 2.3/3.3 因任何解析缺口出现空白单元格。
    for row in nccn_rows:
        key = str(row.get("key") or "").strip()
        if key:
            report_data.set_field(f"nccn_{key}", "未检出")
    for row in imm_pos_rows:
        key = str(row.get("key") or "").strip()
        if key:
            report_data.set_field(f"imm_pos_{key}", "未检出有害变异")
    for row in imm_neg_rows:
        key = str(row.get("key") or "").strip()
        if key:
            report_data.set_field(f"imm_neg_{key}", "未检出有害变异")
    for row in imm_hyper_rows:
        key = str(row.get("key") or "").strip()
        if key:
            report_data.set_field(f"imm_hyper_{key}", "未检出有害变异")

    # Legacy templates may still contain these fields even if a custom rule omits
    # them, so keep defaults available until template contracts are panel-scoped.
    for row in _DEFAULT_IMMUNE_POSITIVE_ROWS if pc.use_crc_defaults else ():
        key = str(row.get("key") or "").strip()
        if key and report_data.get_field(f"imm_pos_{key}") is None:
            report_data.set_field(f"imm_pos_{key}", "未检出有害变异")
    for row in _DEFAULT_IMMUNE_NEGATIVE_ROWS if pc.use_crc_defaults else ():
        key = str(row.get("key") or "").strip()
        if key and report_data.get_field(f"imm_neg_{key}") is None:
            report_data.set_field(f"imm_neg_{key}", "未检出有害变异")
    for row in _DEFAULT_IMMUNE_HYPERPROGRESSION_ROWS if pc.use_crc_defaults else ():
        key = str(row.get("key") or "").strip()
        if key and report_data.get_field(f"imm_hyper_{key}") is None:
            report_data.set_field(f"imm_hyper_{key}", "未检出有害变异")

    # 构建基因→变异映射（同一基因可能有多个变异）
    gene_variants: Dict[str, List[Dict[str, str]]] = {}
    for v in all_variants:
        g = v.get("gene", "").upper()
        if g:
            gene_variants.setdefault(g, []).append(v)

    # 从原始 Variations 补充（all_variants 可能被 ExistInsmall358 过滤）
    raw_variations = excel_data.get_table_data("Variations") or []
    allow_gene_fallback = not _has_explicit_gene_class_labels(raw_variations)
    for r in raw_variations:
        g = _norm_text(r.get("Gene_Symbol") or r.get("Gene"))
        if not g:
            continue
        gene_class = _get_gene_class(
            g,
            r.get("ExistIn552"),
            panel_config=panel_config,
            allow_gene_fallback=allow_gene_fallback,
        )
        if not gene_class:
            continue
        c = _norm_text(r.get("cHGVS"))
        if not c or not c.startswith("c."):
            continue
        g_upper = g.upper()
        # 检查是否已在 all_variants 中
        existing = gene_variants.get(g_upper, [])
        already = any(ev.get("cHGVS") == c for ev in existing)
        if not already:
            p = _norm_text(r.get("pHGVS_S") or r.get("pHGVS_A"))
            gene_variants.setdefault(g_upper, []).append({
                "gene": g, "cHGVS": c, "pHGVS": p or "",
                "exon": _norm_text(r.get("ExIn_ID")),
                "gene_class": gene_class,
                "transcript": _norm_text(r.get("Transcript")),
            })

    # 合并 CNV 数据（NCCN 表需要检测 ERBB2 扩增等）
    cnv_data = excel_data.get_table_data("Cnv") or []
    for r in cnv_data:
        g = _norm_text(r.get("Gene") or r.get("gene"))
        if not g:
            continue
        status = source_status(r)
        if status:
            gene_variants.setdefault(g.upper(), []).append({
                "gene": g, "cHGVS": f"CNV:{status}", "pHGVS": "",
                "exon": "", "cnv_type": status, "cnv_kind": cnv_kind(r),
            })

    # 合并 Fusion 数据（NCCN 表需要检测 ALK/RET/NTRK/ROS1 融合等）
    fusion_data = excel_data.get_table_data("Fusion") or []
    for r in fusion_data:
        g1 = _norm_text(r.get("Gene1") or r.get("gene1"))
        g2 = _norm_text(r.get("Gene2") or r.get("gene2"))
        for g in [g1, g2]:
            if g:
                gene_variants.setdefault(g.upper(), []).append({
                    "gene": g, "cHGVS": f"融合:{g1}-{g2}", "pHGVS": "",
                    "exon": "融合",
                })

    cnv_observations: Dict[str, Dict[str, Any]] = {}

    def _cnv_review(gene: str) -> str:
        symbol = gene.strip().upper()
        if symbol not in cnv_observations:
            cnv_observations[symbol] = cnv_observation(
                excel_data, symbol, panel_id=panel_id,
                template_id=report_data.metadata.get("resolved_template_id", ""),
            )
        return cnv_observations[symbol]["review"]

    def _format_result(gene_key: str, exon_filter: str = "") -> str:
        """格式化检测结果：检出时返回 cHGVS，pHGVS；未检出时返回标准文本。"""
        if pc.lung_guideline_drug_rows and ("扩增" in exon_filter or "amp" in exon_filter.lower()):
            review = _cnv_review(gene_key)
            if review:
                return review
        variants = gene_variants.get(gene_key.upper(), [])
        if not variants:
            return "未检出"

        if exon_filter:
            # 按外显子过滤
            ef = exon_filter.lower()
            filtered = []
            for v in variants:
                exon = str(v.get("exon", "")).lower()
                c_hgvs = v.get("cHGVS", "")
                c_hgvs_norm = str(c_hgvs or "")
                c_hgvs_upper = c_hgvs_norm.upper()
                c_hgvs_lower = c_hgvs_norm.lower()
                is_fusion = "融合" in c_hgvs_norm or "融合" in exon or "fusion" in c_hgvs_lower
                is_cnv = (
                    c_hgvs_upper.startswith("CNV:")
                    or "扩增" in c_hgvs_norm
                    or "amp" in c_hgvs_lower
                )
                # 匹配外显子号或特殊类型
                if ef.startswith("ex") or ef.startswith("外显子"):
                    exon_num = re.search(r"\d+", ef)
                    if exon_num and exon_num.group() in exon:
                        filtered.append(v)
                elif "融合" in ef or "fusion" in ef:
                    # 只匹配融合类型的条目
                    if "融合" in c_hgvs or "融合" in exon:
                        filtered.append(v)
                elif "扩增" in ef or "amp" in ef:
                    # 只匹配 CNV 扩增类型的条目
                    if is_cnv and v.get("cnv_kind") == "amp":
                        filtered.append(v)
                elif "突变" in ef or "mut" in ef:
                    # "突变"行只展示 SNV/indel 等序列变异，避免混入同基因 CNV/Fusion。
                    if not is_cnv and not is_fusion:
                        filtered.append(v)
                elif "密码子" in ef:
                    # 特殊：BRAF 密码子600 → 检查 p.V600
                    if "600" in ef and "V600" in (v.get("pHGVS", "") or c_hgvs):
                        filtered.append(v)
                elif "跳跃" in ef:
                    filtered.append(v)
            variants = filtered

        if not variants:
            return "未检出"

        # 格式化为 cHGVS，pHGVS
        parts = []
        for v in variants:
            c = v.get("cHGVS", "")
            p = v.get("pHGVS", "")
            if not c:
                continue
            annotation = (
                "（意义未明变异）"
                if v.get("gene_class") == "Ⅲ类"
                else ""
            )
            if p and p not in ("--", "*", ""):
                parts.append(f"{c}，{p}{annotation}")
            else:
                parts.append(f"{c}{annotation}")
        return "\n".join(parts) if parts else "未检出"

    def _immune_eligible_variants(gene_key: str) -> List[Dict[str, str]]:
        """Return immune-table variants after I/II class filtering."""
        return [
            v for v in gene_variants.get(gene_key.upper(), [])
            if v.get("gene_class") in {"Ⅰ类", "Ⅱ类"}
        ]

    def _immune_result(gene_key: str) -> str:
        """免疫基因检测结果：检出时返回变异详情；未检出时返回标准文本。"""
        variants = _immune_eligible_variants(gene_key)
        if not variants:
            return "未检出有害变异"
        parts = []
        for v in variants:
            c = v.get("cHGVS", "")
            p = v.get("pHGVS", "")
            if not c:
                continue
            if p and p not in ("--", "*", ""):
                parts.append(f"{c}，{p}")
            else:
                parts.append(c)
        return "\n".join(parts) if parts else "未检出有害变异"

    def _genes_from_row(row: Dict[str, Any]) -> List[str]:
        return _as_upper_gene_list(row.get("genes"))

    def _display_label(row: Dict[str, Any]) -> str:
        explicit = (
            row.get("display")
            or row.get("display_gene")
            or row.get("display_genes")
            or row.get("label")
        )
        if explicit:
            return _norm_text(explicit)
        return "/".join(_genes_from_row(row))

    def _table_row(
        *,
        key: str,
        gene: str,
        result: str,
        content: str = "",
        interpretation: str = "",
    ) -> Dict[str, str]:
        row = {
            "key": key,
            "gene": gene,
            "genes": gene,
            "content": content,
            "match": content,
            "result": result,
            "interpretation": interpretation,
        }
        row.update(
            {
                "检测基因": gene,
                "检测内容": content,
                "检测结果": result,
                "基因": gene,
                "临床解读": interpretation,
            }
        )
        return row

    def _format_gene_prefixed_variants(
        variants: List[Dict[str, str]],
    ) -> str:
        found = []
        for v in variants:
            c = v.get("cHGVS", "")
            p = v.get("pHGVS", "")
            g = v.get("gene", "")
            if p and p not in ("--", "*", ""):
                found.append(f"{g}：{c}，{p}")
            elif c:
                found.append(f"{g}：{c}")
        return "\n".join(found) if found else "未检出有害变异"

    def _immune_variants_for_genes(genes: List[str]) -> List[Dict[str, str]]:
        variants: List[Dict[str, str]] = []
        for gene in genes:
            variants.extend(_immune_eligible_variants(gene))
        return _sort_variants_by_grouped_vaf(variants)

    def _immune_row_result(row: Dict[str, Any]) -> str:
        genes = _genes_from_row(row)
        mode = str(row.get("mode") or "direct").strip() or "direct"
        if not genes:
            return "未检出有害变异"
        if row.get("cnv_review"):
            observations = [_cnv_review(gene) for gene in genes]
            observations = [value for value in observations if value]
            if observations:
                # 扩增专行只承载拷贝数证据，不能把同基因点突变列成扩增结果。
                if mode == "cnv_amp":
                    return "\n".join(observations)
                sequence_result = _format_gene_prefixed_variants(_immune_variants_for_genes(genes))
                return "\n".join(
                    ([] if sequence_result == "未检出有害变异" else [sequence_result])
                    + observations
                )

        # These rows require evidence that is not established by an ordinary
        # sequence-variant row.  Keep them visible in the reviewed table, but
        # do not turn a class-I/II SNV into an immune benefit/resistance claim.
        if mode in {"confirmed_functional_loss", "non_sequence_biomarker"}:
            return "未检出有害变异"

        if mode == "co_mutation":
            grouped = [_immune_eligible_variants(gene) for gene in genes]
            if not grouped or any(not variants for variants in grouped):
                return "未检出有害变异"
            return _format_gene_prefixed_variants(
                _sort_variants_by_grouped_vaf(
                    [variant for variants in grouped for variant in variants]
                )
            )

        if mode == "gene_group":
            return _format_gene_prefixed_variants(_immune_variants_for_genes(genes))

        if mode in {"exact_variant", "exact_variant_group"}:
            matched = []
            selectors = (
                row.get("selectors")
                if mode == "exact_variant_group"
                else [row]
            )
            for selector in selectors or []:
                if not isinstance(selector, dict):
                    continue
                selector_genes = _as_upper_gene_list(selector.get("genes"))
                for gene in selector_genes:
                    for variant in _immune_eligible_variants(gene):
                        if _variant_override_matches(
                            selector,
                            str(variant.get("gene") or gene),
                            str(variant.get("cHGVS") or ""),
                            str(variant.get("pHGVS") or ""),
                            str(
                                variant.get("locus")
                                or variant.get("variant_site")
                                or ""
                            ),
                            gene_class=str(variant.get("gene_class") or ""),
                            transcript=str(variant.get("transcript") or ""),
                        ):
                            matched.append(variant)
            return _format_gene_prefixed_variants(
                _sort_variants_by_grouped_vaf(matched)
            )

        if mode == "display_only":
            return "未检出有害变异"

        if mode == "variant_pattern":
            patterns = [str(x) for x in row.get("patterns") or [] if str(x)]
            matched = []
            for gene in genes:
                for variant in gene_variants.get(gene.upper(), []):
                    haystack = " ".join(
                        str(variant.get(key) or "")
                        for key in ("cHGVS", "pHGVS", "exon")
                    )
                    if any(pattern in haystack for pattern in patterns):
                        matched.append(variant)
            return (
                "\n".join(str(v.get("cHGVS") or "") for v in matched if v.get("cHGVS"))
                or "未检出有害变异"
            )

        if mode == "cnv_amp":
            val = _format_result(genes[0], str(row.get("match") or "扩增"))
            return "未检出有害变异" if val == "未检出" else val

        if len(genes) == 1:
            return _immune_result(genes[0])
        return _format_gene_prefixed_variants(_immune_variants_for_genes(genes))

    def _first_detected(results: List[str], default: str) -> str:
        for result in results:
            value = str(result or "").strip()
            if value and value not in {"--", default}:
                return value
        return default

    # ===== T[5] NCCN 检测基因表 =====
    nccn_table_rows: List[Dict[str, str]] = []
    previous_nccn_gene = ""
    blank_repeated_nccn_gene = bool(pc.lung_guideline_drug_rows)
    for row in nccn_rows:
        key = str(row.get("key") or "").strip()
        genes = row.get("genes") or []
        match = str(row.get("match") or "").strip()
        if not key:
            continue
        if isinstance(genes, str):
            genes = [genes]
        gene_names = [str(g).strip() for g in genes if str(g).strip()]
        results = [_format_result(gene_name, match) for gene_name in gene_names]
        if len(gene_names) > 1:
            detected = []
            for gene_name, result in zip(gene_names, results):
                if result in {"", "--", "未检出"}:
                    continue
                detected.extend(
                    f"{gene_name}：{line}"
                    for line in str(result).splitlines()
                    if line.strip()
                )
            val = "\n".join(detected) if detected else "未检出"
        else:
            val = _first_detected(results, "未检出")
        val = _derived_screen_result(report_data, val)
        report_data.set_field(f"nccn_{key}", val)
        display_gene = _display_label(row)
        visible_gene = (
            ""
            if blank_repeated_nccn_gene and display_gene == previous_nccn_gene
            else display_gene
        )
        previous_nccn_gene = display_gene
        nccn_table_rows.append(
            _table_row(
                key=key,
                gene=visible_gene,
                content=match,
                result=val,
            )
        )
    report_data.set_table("nccn_results", nccn_table_rows)

    # ===== 肺癌固定指南药物提示表 =====
    # Drugs and explanatory copy are a fixed historical product contract;
    # only the final result column is derived from the current case.
    def _matching_variant_text(gene: str, match: str, sep: str = ",") -> str:
        value = _format_result(gene, match)
        if value in {"", "--", "未检出"}:
            return ""
        return value.replace("，", ",").replace(", ", ",").replace(",", sep)

    def _pattern_variant_text(gene: str, patterns: List[str], sep: str = ",") -> str:
        matched: List[str] = []
        for variant in gene_variants.get(gene.upper(), []):
            haystack = " ".join(
                str(variant.get(key) or "")
                for key in ("cHGVS", "pHGVS", "exon")
            ).upper()
            if not any(pattern.upper() in haystack for pattern in patterns):
                continue
            c_hgvs = str(variant.get("cHGVS") or "").strip()
            p_hgvs = str(variant.get("pHGVS") or "").strip()
            if c_hgvs and p_hgvs and p_hgvs not in {"--", "*"}:
                matched.append(f"{c_hgvs}{sep}{p_hgvs}")
            elif c_hgvs:
                matched.append(c_hgvs)
        return "\n".join(matched)

    def _lung_guideline_result(row: Dict[str, Any]) -> str:
        mode = str(row.get("result_mode") or "any_variant").strip().lower()
        genes = _as_upper_gene_list(row.get("genes"))
        missing = str(row.get("undetected_result") or "未见变异").strip()
        sep = str(row.get("result_hgvs_separator") or ",")

        if mode == "joint_met_amp_egfr_variant":
            met_review = _cnv_review("MET")
            if met_review:
                return f"MET：{met_review}；无法确认联合变异"
            met = _matching_variant_text("MET", "扩增", sep)
            egfr = _matching_variant_text("EGFR", "突变", sep)
            if met and egfr:
                return f"MET：{met}\nEGFR：{egfr}"
            return missing

        if mode == "met_ex14_or_amp":
            met_ex14 = _pattern_variant_text(
                "MET", ["EX14", "EXON14", "外显子14", "C.2888", "C.2942"], sep
            )
            met_amp = _matching_variant_text("MET", "扩增", sep)
            found = [value for value in (met_ex14, met_amp) if value]
            return "；".join(found) if found else missing

        patterns = [
            str(pattern).strip()
            for pattern in row.get("variant_patterns") or []
            if str(pattern).strip()
        ]
        match = str(row.get("match") or "突变").strip()
        found: List[str] = []
        for gene in genes:
            value = (
                _pattern_variant_text(gene, patterns, sep)
                if patterns
                else _matching_variant_text(gene, match, sep)
            )
            if value:
                found.append(f"{gene}：{value}" if len(genes) > 1 else value)
        if not found and row.get("require_fusion_source") and not fusion_data:
            return "未提供可核对的融合记录"
        if not found and patterns and any(
            variant.get("cnv_kind") != "neutral"
            for gene in genes
            for variant in gene_variants.get(gene.upper(), [])
        ):
            # 只评估指定位点：该基因有其他记录时不能写整基因阴性。
            return f"未见{'/'.join(patterns)}变异"
        return "；".join(found) if found else missing

    lung_guideline_rows: List[Dict[str, str]] = []
    for row in pc.lung_guideline_drug_rows:
        result = _lung_guideline_result(row)
        lung_guideline_rows.append(
            {
                "key": str(row.get("key") or ""),
                "gene": str(row.get("display") or "/".join(row.get("genes") or [])),
                "drugs": str(row.get("drugs") or ""),
                "clinical_note": str(row.get("clinical_note") or ""),
                "result": result,
                "检测基因": str(row.get("display") or "/".join(row.get("genes") or [])),
                "本癌种相关治疗药物": str(row.get("drugs") or ""),
                "临床提示": str(row.get("clinical_note") or ""),
                "检测结果": result,
            }
        )
    report_data.set_table(
        "lung_guideline_drug_results",
        lung_guideline_rows,
    )

    # ===== T[6] 免疫正相关基因 =====
    immune_positive_table_rows: List[Dict[str, str]] = []
    for row in imm_pos_rows:
        key = str(row.get("key") or "").strip()
        if not key:
            continue
        val = _derived_screen_result(report_data, _immune_row_result(row))
        report_data.set_field(f"imm_pos_{key}", val)
        immune_positive_table_rows.append(
            _table_row(
                key=key,
                gene=_display_label(row),
                result=val,
                interpretation=str(row.get("interpretation") or "检出有害变异时可能疗效较好。"),
            )
        )
    report_data.set_table("immune_positive_results", immune_positive_table_rows)

    # ===== T[7] 免疫负相关基因 =====
    immune_negative_table_rows: List[Dict[str, str]] = []
    for row in imm_neg_rows:
        key = str(row.get("key") or "").strip()
        if not key:
            continue
        val = _derived_screen_result(report_data, _immune_row_result(row))
        report_data.set_field(f"imm_neg_{key}", val)
        immune_negative_table_rows.append(
            _table_row(
                key=key,
                gene=_display_label(row),
                result=val,
                interpretation=str(row.get("interpretation") or "检出有害变异时可能耐药/疗效不佳。"),
            )
        )
    report_data.set_table("immune_negative_results", immune_negative_table_rows)

    # ===== T[8] 免疫超进展基因 =====
    immune_hyper_table_rows: List[Dict[str, str]] = []
    for row in imm_hyper_rows:
        key = str(row.get("key") or "").strip()
        if not key:
            continue
        val = _derived_screen_result(report_data, _immune_row_result(row))
        report_data.set_field(f"imm_hyper_{key}", val)
        immune_hyper_table_rows.append(
            _table_row(
                key=key,
                gene=_display_label(row),
                result=val,
                interpretation=str(row.get("interpretation") or "检出有害变异时可能与超进展相关。"),
            )
        )
    report_data.set_table("immune_hyperprogression_results", immune_hyper_table_rows)
    if pc.lung_guideline_drug_rows:
        review_genes = list(dict.fromkeys(
            gene for row in imm_hyper_rows if row.get("cnv_review")
            for gene in _genes_from_row(row) if _cnv_review(gene)
        ))
        sources = cnv_source_summary(cnv_observations)
        report_data.set_field("cnv_sources", sources)
        report_data.set_field("cnv_review_required", bool(sources["review_genes"]))
        report_data.set_field("cnv_review_genes", sources["review_genes"])
        if review_genes:
            previous = str(report_data.get_field("immuno_hyperprogression_genes") or "")
            observation = "CNV待复核：" + cnv_source_summary({
                gene: cnv_observations[gene] for gene in review_genes
            })["message"]
            text = "\n".join([previous, observation]) if previous and previous != "未检出" else observation
            report_data.set_field("immuno_hyperprogression_genes", text)
            report_data.set_field("immune_hyperprogression_result", text)


def _resolve_panel_filter_column(
    excel_data: ExcelDataSource,
    panel_config: PanelConfig,
) -> Optional[str]:
    """Pick the first panel-declared membership/classification column."""
    variations_data = excel_data.get_table_data("Variations") or []
    if not variations_data:
        return next(iter(panel_config.variant_filter_columns), None)
    first_row_keys = set(variations_data[0].keys()) if variations_data[0] else set()
    for candidate in panel_config.variant_filter_columns:
        if candidate in first_row_keys:
            return candidate
    return None


def _select_crc_approved_drugs(
    panel_config: PanelConfig,
    part2_rows: Optional[List[Dict[str, Any]]] = None,
) -> Tuple[List[Dict[str, str]], List[str], int]:
    """Select and render CRC 2.2 rows under the active Panel rule."""
    selection = select_approved_drug_rows(
        panel_config.approved_drug_rows,
        part2_rows or [],
        mode=panel_config.approved_drug_rows_display_mode,
    )
    rows: List[Dict[str, str]] = []
    for row in selection.rows:
        drug = _join_text_value(row.get("drug") or row.get("Drug"))
        gene = _join_text_value(row.get("gene") or row.get("Gene"))
        indication = _norm_text(
            row.get("indication")
            or row.get("药物适应情况")
            or row.get("recommendation")
        )
        if not drug and not gene and not indication:
            continue
        rows.append(
            {
                "Drug": drug,
                "Gene": gene,
                "药物适应情况": indication,
            }
        )
    return rows, selection.suppressed_names, selection.total_count


def _build_crc_approved_drugs(
    panel_config: PanelConfig,
    part2_rows: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, str]]:
    """Build the CRC 2.2 approved/backup targeted-drug table from YAML config."""
    rows, _, _ = _select_crc_approved_drugs(panel_config, part2_rows)
    return rows


def _load_drug_brand_config(
    *, base_path: Optional[str] = None
) -> Tuple[Dict[str, str], List[str]]:
    """Load brand mappings and their explicit targeted-summary order.

    ``brands`` is a lookup mapping, while ``targeted_summary_order`` is the
    report-group-reviewed presentation order. Keeping them separate prevents a
    YAML formatter or config editor from silently changing clinical report
    output by reordering mapping keys.
    """
    candidates: List[Path] = []
    if base_path:
        root = Path(str(base_path)).expanduser().resolve()
        candidates.append(root / "config" / "drug_brands.yaml")
    candidates.append(Path("config") / "drug_brands.yaml")
    candidates.append(Path(__file__).resolve().parents[2] / "config" / "drug_brands.yaml")

    for path in candidates:
        if not path.exists():
            continue
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        brands = raw.get("brands") if isinstance(raw, dict) else None
        if not isinstance(brands, dict):
            raise ValueError(f"Invalid drug brand config (brands mapping missing): {path}")
        brand_map = {
            str(drug).strip(): str(brand).strip()
            for drug, brand in brands.items()
            if str(drug).strip() and str(brand).strip()
        }
        configured_order = raw.get("targeted_summary_order") or []
        if configured_order and not isinstance(configured_order, list):
            raise ValueError(
                f"Invalid drug brand config (targeted_summary_order must be a list): {path}"
            )
        ordered = [str(drug).strip() for drug in configured_order if str(drug).strip()]
        if len(ordered) != len(set(ordered)):
            raise ValueError(
                f"Invalid drug brand config (duplicate targeted summary drug): {path}"
            )
        unknown = [drug for drug in ordered if drug not in brand_map]
        if unknown:
            raise ValueError(
                "Invalid drug brand config (ordered drug missing from brands): "
                + ", ".join(unknown)
            )
        # Mappings not governed by the CRC targeted-note order (for example
        # immune-table-only drugs) remain eligible and follow mapping order.
        ordered_set = set(ordered)
        ordered.extend(drug for drug in brand_map if drug not in ordered_set)
        return brand_map, ordered
    return {}, []


def _load_drug_brand_map(*, base_path: Optional[str] = None) -> Dict[str, str]:
    """Backward-compatible mapping-only view of the brand configuration."""
    brand_map, _ordered = _load_drug_brand_config(base_path=base_path)
    return brand_map


def _non_overlapping_brand_matches(text: str, brand_names: List[str]) -> Set[str]:
    """Return drug names matched without nested-name false positives.

    For example, ``替西罗莫司`` contains ``西罗莫司``. The old independent
    substring scan reported both even when only the longer drug was present.
    Longest-first interval selection keeps the actual longer token while still
    allowing the shorter drug to match at a separate occurrence.
    """
    candidates: List[Tuple[int, int, str]] = []
    for drug in brand_names:
        start = text.find(drug)
        while start >= 0:
            candidates.append((start, start + len(drug), drug))
            start = text.find(drug, start + 1)

    accepted_ranges: List[Tuple[int, int]] = []
    matched: Set[str] = set()
    for start, end, drug in sorted(
        candidates,
        key=lambda item: (-(item[1] - item[0]), item[0], item[2]),
    ):
        overlaps = any(
            start < accepted_end and end > accepted_start
            for accepted_start, accepted_end in accepted_ranges
        )
        if overlaps:
            continue
        accepted_ranges.append((start, end))
        matched.add(drug)
    return matched


def build_targeted_drug_brand_summary(
    variants: List[Dict[str, str]],
    *,
    base_path: Optional[str] = None,
) -> str:
    """Build marketed-drug brand summary from final displayed drug columns.

    The source is the already-filtered 2.1 variants table, so III/hidden rows
    cannot leak into the brand summary. The brand map is maintained in config.
    """
    summary, _warnings = _build_targeted_drug_brand_summary_result(
        variants,
        base_path=base_path,
    )
    return summary


def _build_targeted_drug_brand_summary_result(
    variants: List[Dict[str, str]],
    *,
    base_path: Optional[str] = None,
    brand_display: Optional[dict] = None,
) -> Tuple[str, List[str]]:
    """Return the summary plus machine-readable mapping review warnings."""
    placeholders = {"", "-", "--", "—"}
    drug_texts = []
    for row in variants:
        values = [
            str(row.get(key) or "").strip()
            for key in ("benefit_drugs", "caution_drugs")
        ]
        values = [value for value in values if value not in placeholders]
        if values:
            drug_texts.append("\n".join(values))
    if not drug_texts:
        return "", []

    brand_map, summary_order = _load_drug_brand_config(base_path=base_path)
    if not brand_map:
        LOGGER.warning(
            "Targeted drug rows are non-empty but drug brand config is unavailable"
        )
        return "", ["BRAND_CONFIG_MISSING"]

    # 项目级商品名：只补共享表没有的药，不能改写共享表已有的商品名。
    panel_brands = (brand_display or {}).get("brands") or {}
    if panel_brands:
        if not (brand_display or {}).get("brands_source") or any(
            not str(name or "").strip() or drug in brand_map
            for drug, name in panel_brands.items()
        ):
            raise ValueError("Invalid panel brand name")
        brand_map = {**brand_map, **panel_brands}

    seen: Set[str] = set()
    brand_names = list(brand_map)

    for text in drug_texts:
        seen.update(_non_overlapping_brand_matches(text, brand_names))

    if brand_display:
        # Do not change the shared CRC order or add aliases for drugs that
        # occur only in the reference, guidelines, or research paragraphs.
        brand_map = dict(brand_map)
        for drug, row in brand_display.get("aliases", {}).items():
            if not row.get("source") or not row.get("name") or drug in brand_map:
                raise ValueError(f"Invalid panel brand alias: {drug}")
            brand_map[drug] = row["name"]
            token = re.compile(
                r"(?<![\w-])" + re.escape(drug) + r"(?![\w-])", re.IGNORECASE
            )
            if any(token.search(text) for text in drug_texts):
                seen.add(drug)
        priority = brand_display.get("order") or []
        if any(drug not in brand_map for drug in priority) or len(priority) != len(set(priority)):
            raise ValueError("Unknown or repeated panel brand name")
        summary_order = list(dict.fromkeys([*priority, *summary_order, *brand_map]))

    if not seen:
        LOGGER.warning(
            "Targeted drug rows are non-empty but no configured marketed drug matched; "
            "brand mapping review is required"
        )
        return "", ["NO_CONFIGURED_BRAND_MATCH"]

    drugs = [drug for drug in summary_order if drug in seen]
    return "、".join(f"{drug}[{brand_map[drug]}]" for drug in drugs) + "。", []


def _detected_variant_for_override(
    override: Dict[str, Any],
    report_data: ReportData,
) -> Optional[Dict[str, Any]]:
    """Return the detected row matched by a reviewed variant selector.

    Reviewed overrides can add/replace drug text, but they must never create a
    variant that was not actually detected in the current Excel result.
    """
    candidate_tables = ("variants", "summary_variants", "variants_2_1")
    for table_name in candidate_tables:
        for row in report_data.get_table(table_name) or []:
            gene = _norm_text(row.get("gene") or row.get("Gene"))
            c_hgvs = _norm_text(row.get("cHGVS") or row.get("c_hgvs"))
            p_hgvs = _norm_text(row.get("pHGVS") or row.get("p_hgvs"))
            locus = _norm_text(row.get("locus") or row.get("variant_site"))
            gene_class = _norm_text(
                row.get("gene_class")
                or row.get("variant_level")
                or row.get("level")
                or row.get("classification")
            )
            transcript = _norm_text(
                row.get("transcript") or row.get("Transcript")
            )
            if _variant_override_matches(
                override,
                gene,
                c_hgvs,
                p_hgvs,
                locus,
                gene_class=gene_class,
                transcript=transcript,
            ):
                return row
    return None


def _override_has_detected_variant(
    override: Dict[str, Any],
    report_data: ReportData,
) -> bool:
    return _detected_variant_for_override(override, report_data) is not None


def _patch_reviewed_variant_override_rows(
    report_data: ReportData,
    panel_config: PanelConfig,
) -> None:
    """Apply reviewed YAML variant overrides to rendered 2.1 and summary tables."""
    overrides = panel_config.reviewed_variant_overrides
    blocked_overrides = panel_config.blocked_reviewed_variant_overrides
    if not overrides and not blocked_overrides:
        return

    rows = report_data.get_table("variants_2_1") or []
    changed = False
    for row in rows:
        gene = _norm_text(row.get("gene")).upper()
        locus = _norm_text(row.get("locus"))
        gene_class = _norm_text(
            row.get("gene_class")
            or row.get("variant_level")
            or row.get("level")
            or row.get("classification")
        )
        transcript = _norm_text(
            row.get("transcript") or row.get("Transcript")
        )
        override, blocked = _select_reviewed_variant_override(
            panel_config,
            gene,
            locus=locus,
            gene_class=gene_class,
            transcript=transcript,
        )
        if not override:
            continue
        if blocked:
            row["benefit_drugs"] = "--"
            row["caution_drugs"] = "--"
            row["research_drugs"] = "--"
            changed = True
            continue
        benefit, caution = _drugs_from_override(override)
        research = _research_drugs_from_override(override)
        if benefit or caution or research:
            row["benefit_drugs"] = benefit or "--"
            row["caution_drugs"] = caution or "--"
            row["research_drugs"] = research or "--"
            changed = True
    if changed:
        report_data.set_table("variants_2_1", rows)

    tips = list(report_data.get_table("targeted_drug_tips") or [])
    for override in overrides:
        benefit, caution = _drugs_from_override(override)
        if not (benefit or caution):
            continue
        detected = _detected_variant_for_override(override, report_data)
        if detected is None:
            continue
        detected_gene = _norm_text(
            detected.get("gene") or detected.get("Gene")
        )
        detected_c = _norm_text(
            detected.get("cHGVS") or detected.get("c_hgvs")
        )
        detected_p = _norm_text(
            detected.get("pHGVS") or detected.get("p_hgvs")
        )
        detected_locus = _norm_text(
            detected.get("locus") or detected.get("variant_site")
        )
        detected_class = _norm_text(
            detected.get("gene_class")
            or detected.get("variant_level")
            or detected.get("level")
            or detected.get("classification")
        )
        detected_transcript = _norm_text(
            detected.get("transcript") or detected.get("Transcript")
        )
        selected, blocked = _select_reviewed_variant_override(
            panel_config,
            detected_gene,
            detected_c,
            detected_p,
            detected_locus,
            gene_class=detected_class,
            transcript=detected_transcript,
        )
        # Do not let a lower-specificity active row re-open a selector that is
        # held by a more-specific pending rule.
        if blocked or selected != override:
            continue
        genes = sorted(_override_gene_values(override))
        if not genes:
            continue
        c_values = _as_text_list(override.get("c_hgvs") or override.get("cHGVS"))
        p_values = _as_text_list(override.get("p_hgvs") or override.get("pHGVS"))
        gene = genes[0]
        variant_site = _norm_text(override.get("variant_site"))
        if not variant_site:
            site_parts = []
            if c_values:
                site_parts.append(c_values[0])
            if p_values:
                site_parts.append(p_values[0])
            variant_site = ",\n".join(site_parts)
        if not variant_site:
            continue
        has_tip = False
        for row in tips:
            if not _variant_override_matches(
                override,
                _norm_text(row.get("gene")),
                locus=_norm_text(row.get("variant_site")),
                gene_class=_norm_text(
                    row.get("gene_class")
                    or row.get("variant_level")
                    or row.get("level")
                    or row.get("classification")
                    or detected_class
                ),
                transcript=_norm_text(
                    row.get("transcript") or row.get("Transcript")
                ),
            ):
                continue
            row["variant_site"] = variant_site
            row["transcript"] = detected_transcript
            row["benefit_drugs"] = benefit or "--"
            row["caution_drugs"] = caution or "--"
            has_tip = True
            changed = True
            break
        if has_tip:
            continue
        tips.append(
            {
                "gene": gene,
                "variant_site": variant_site,
                "transcript": detected_transcript,
                "gene_class": detected_class,
                "benefit_drugs": benefit or "--",
                "caution_drugs": caution or "--",
            }
        )
    report_data.set_table("targeted_drug_tips", tips)


def _ctdrug_value(row: Dict[str, Any], keys: Tuple[str, ...]) -> str:
    for key in keys:
        value = _norm_text(row.get(key))
        if value:
            return value
    return ""


def _normalize_ctdrug_text(value: Any, uncovered_display: str = "未覆盖") -> str:
    text = _norm_text(value)
    return uncovered_display if text.lower() == "uncovered" else text


def _chinese_drug_display(value: Any) -> str:
    text = _norm_text(value)
    match = re.match(r"^([^（(]+)[（(]([^）)]+)", text)
    if not match:
        return text
    before = match.group(1).strip()
    inside = match.group(2).strip()
    if not re.search(r"[\u4e00-\u9fff]", before) and re.search(
        r"[\u4e00-\u9fff]", inside
    ):
        return inside
    return before


def _ctdrug_dimension(values: List[str], *, dimension: str) -> str:
    """Conservatively summarize explicit CtDrug direction words."""
    text = " ".join(values)
    if not text:
        return "/"
    if dimension == "efficacy":
        high_terms = (
            "疗效较好",
            "疗效好",
            "有效性可能较高",
            "有效性较高",
            "有效性高",
            "药物敏感性可能较高",
            "敏感性可能较高",
            "敏感性较高",
            "敏感性高",
            "获益较高",
        )
        low_terms = (
            "疗效较差",
            "疗效差",
            "有效性可能较低",
            "有效性较低",
            "有效性低",
            "药物敏感性可能较低",
            "敏感性可能较低",
            "敏感性较低",
            "敏感性低",
            "获益较低",
            "耐药",
        )
    else:
        high_terms = (
            "毒副作用风险可能较高",
            "毒副作用可能较高",
            "毒性可能较高",
            "毒性较高",
            "毒性高",
            "毒副作用较高",
            "毒副作用高",
            "不良反应风险较高",
            "不良反应风险高",
            "副作用增加",
            "毒性增加",
        )
        low_terms = (
            "毒副作用风险可能较低",
            "毒副作用可能较低",
            "毒性可能较低",
            "毒性较低",
            "毒性低",
            "毒副作用较低",
            "毒副作用低",
            "不良反应风险较低",
            "不良反应风险低",
            "副作用减少",
            "毒性降低",
        )
    score = sum(text.count(term) for term in high_terms) - sum(
        text.count(term) for term in low_terms
    )
    if score > 0:
        return "可能较高"
    if score < 0:
        return "可能较低"
    if any(term in text for term in ("居中", "中等", "一般")):
        return "可能居中"
    return "/"


def _build_lung_chemotherapy_tables(
    report_data: ReportData,
    excel_data: ExcelDataSource,
    panel_config: PanelConfig,
) -> None:
    rule = panel_config.chemotherapy_rule
    if not panel_config.chemotherapy_module_enabled or not isinstance(rule, dict):
        return
    if str(rule.get("profile") or "") != "lung_historical_ctdrug_v1":
        return

    uncovered = str(rule.get("uncovered_display") or "未覆盖")
    allowed_levels = {
        str(value).strip().upper()
        for value in rule.get("detail_allowed_levels") or []
        if str(value).strip()
    }

    # The historical appendix only admits 1B/2A/2B evidence. Keep the mapped
    # per-drug tables, but normalize their display-only fields in one place.
    for table_name, rows in list(report_data.context.items()):
        if not table_name.startswith("drug_") or not isinstance(rows, list):
            continue
        filtered: List[Dict[str, Any]] = []
        for raw_row in rows:
            if not isinstance(raw_row, dict):
                continue
            level = _ctdrug_value(raw_row, ("Level", "level", "等级", "Evidence"))
            if allowed_levels and level.upper() not in allowed_levels:
                continue
            row = dict(raw_row)
            raw_drug = _ctdrug_value(row, ("Drug", "药物", "药物名称"))
            row["DrugDisplay"] = _chinese_drug_display(
                row.get("DrugDisplay") or raw_drug
            )
            row["药物名称"] = row["DrugDisplay"]
            for key in (
                "Result",
                "result",
                "检测结果",
                "用药提示",
                "recommendation",
            ):
                if key in row:
                    row[key] = _normalize_ctdrug_text(row.get(key), uncovered)
            filtered.append(row)
        report_data.set_table(table_name, filtered)

    ctdrug_rows = [
        row
        for row in (excel_data.get_table_data("CtDrug") or [])
        if isinstance(row, dict)
    ]
    ct1000_summaries = [
        row
        for row in (excel_data.get_table_data("Ct1000_summary") or [])
        if isinstance(row, dict)
    ]
    base_summaries: Dict[str, Dict[str, str]] = {}
    for item in rule.get("base_drugs") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        aliases = [
            str(alias).strip()
            for alias in item.get("aliases") or []
            if str(alias).strip()
        ]
        def matches_drug(name: str) -> bool:
            if item.get("source_match") != "exact_molecule":
                return any(alias in name for alias in aliases)
            # Both sides of a bilingual name must identify the same molecule.
            # A combination or a mismatched translation is not a single drug.
            names = [part.strip().casefold() for part in re.split(r"[（()）]", name) if part.strip()]
            allowed = {alias.casefold() for alias in aliases}
            return bool(names) and all(part in allowed for part in names)

        matching_summaries = [
            row for row in ct1000_summaries
            if matches_drug(str(row.get("source_drug") or row.get("drug") or ""))
            and (
                not item.get("require_explicit_summary")
                or all(matches_drug(str(name)) for name in row.get("source_drugs") or [])
            )
        ]
        source_summary = matching_summaries[0] if matching_summaries else None
        if item.get("require_explicit_summary") and len({
            (str(row.get("efficacy") or "/"), str(row.get("toxicity") or "/"))
            for row in matching_summaries
        }) > 1:
            source_summary = None
        if source_summary is not None:
            source_genes = source_summary.get("genes") or []
            if isinstance(source_genes, str):
                source_genes = [
                    value.strip()
                    for value in re.split(r"[、,，]", source_genes)
                    if value.strip()
                ]
            base_summaries[key] = {
                "genes": (
                    "、".join(str(value) for value in source_genes)
                    if source_genes
                    else "/"
                ),
                "efficacy": str(source_summary.get("efficacy") or "/"),
                "toxicity": str(source_summary.get("toxicity") or "/"),
            }
            continue

        if item.get("require_explicit_summary"):
            missing = str(item.get("missing_evidence_display") or "未提供同药物证据")
            base_summaries[key] = {"genes": "/", "efficacy": missing, "toxicity": missing}
            continue

        prediction_genes = {
            str(gene).strip().upper()
            for gene in item.get("prediction_genes") or []
            if str(gene).strip()
        }
        matched: List[Dict[str, Any]] = []
        for row in ctdrug_rows:
            drug_name = _ctdrug_value(row, ("药物", "Drug", "药物名称"))
            if matches_drug(drug_name):
                gene = _ctdrug_value(row, ("检测基因", "Gene", "基因"))
                if prediction_genes and gene.upper() not in prediction_genes:
                    continue
                matched.append(row)
        genes: List[str] = []
        statements: List[str] = []
        for row in matched:
            gene = _ctdrug_value(row, ("检测基因", "Gene", "基因"))
            if gene and gene not in genes:
                genes.append(gene)
            statement = _ctdrug_value(
                row,
                (
                    "用药提示（仅供参考）",
                    "用药提示",
                    "Recommendation",
                    "检测结果",
                    "Result",
                    "用药详细描述",
                ),
            )
            if statement:
                statements.append(_normalize_ctdrug_text(statement, uncovered))
        base_summaries[key] = {
            "genes": "、".join(genes) if genes else "/",
            "efficacy": _ctdrug_dimension(statements, dimension="efficacy"),
            "toxicity": _ctdrug_dimension(statements, dimension="toxicity"),
        }

    def _combined_row(item: Dict[str, Any], *, regimen: bool = False) -> Dict[str, str]:
        component_rows = [
            base_summaries.get(str(key), {})
            for key in item.get("components") or []
        ]
        genes: List[str] = []
        for component in component_rows:
            for gene in str(component.get("genes") or "").split("、"):
                if gene and gene != "/" and gene not in genes:
                    genes.append(gene)

        def combine(field: str) -> str:
            values = [str(component.get(field) or "/") for component in component_rows]
            if "未提供同药物证据" in values:
                return "未提供同药物证据"
            # A multi-drug conclusion requires a source conclusion for every
            # component; otherwise displaying the known component alone would
            # silently overstate the evidence for the whole regimen.
            if not values or any(value == "/" for value in values):
                return "/"
            scores = {
                "可能较低": 0.0,
                "低": 0.0,
                "可能居中": 1.0,
                "中": 1.0,
                "可能较高": 2.0,
                "高": 2.0,
            }
            numeric = [scores[value] for value in values if value in scores]
            if not numeric:
                return values[0] if len(set(values)) == 1 else "/"
            average = sum(numeric) / len(numeric)
            if average >= 1.5:
                return "可能较高"
            if average >= 0.5:
                return "可能居中"
            return "可能较低"

        display = str(item.get("display") or "")
        row = {
            "drug": display,
            "regimen": display,
            "genes": "、".join(genes) if genes else "/",
            "efficacy": combine("efficacy"),
            "toxicity": combine("toxicity"),
            "药物": display,
            "化疗方案": display,
            "相关基因": "、".join(genes) if genes else "/",
            "有效性": combine("efficacy"),
            "毒副作用": combine("toxicity"),
        }
        if regimen:
            row["方案"] = display
        return row

    prediction_rows = [
        _combined_row(item)
        for item in rule.get("prediction_rows") or []
        if isinstance(item, dict)
    ]
    regimen_rows = [
        _combined_row(item, regimen=True)
        for item in rule.get("regimen_rows") or []
        if isinstance(item, dict)
    ]
    dosage_rows = []
    for item in rule.get("dosage_rows") or []:
        if not isinstance(item, dict):
            continue
        regimen = str(item.get("regimen") or "")
        dosage = str(item.get("dosage") or "")
        dosage_rows.append(
            {
                "regimen": regimen,
                "dosage": dosage,
                "化疗方案": regimen,
                "用法用量": dosage,
            }
        )

    base_drug_displays = {
        str(item.get("display") or "")
        for item in rule.get("base_drugs") or []
        if isinstance(item, dict)
    }
    summary_rank = {
        str(item.get("display") or ""): int(item.get("summary_rank"))
        for item in rule.get("prediction_rows") or []
        if isinstance(item, dict) and item.get("summary_rank") is not None
    }
    preferred_rows = [
        (index, row)
        for index, row in enumerate(prediction_rows)
        if row["drug"] not in base_drug_displays
        and row["efficacy"] == "可能较高"
        and row["toxicity"] == "可能较低"
    ]
    preferred_rows.sort(
        key=lambda item: (summary_rank.get(item[1]["drug"], 10_000 + item[0]))
    )
    # Use the regimen abbreviations the final report itself defines in its
    # regimen table (e.g. "GP（吉西他滨+顺铂）"); abbreviated regimens lead.
    abbreviated: dict[str, str] = {}
    for row in regimen_rows:
        display = str(row.get("regimen") or "")
        match = re.match(r"^([A-Z]{2,3})（([^（）]+)）", display)
        if match:
            abbreviated.setdefault(match.group(2), f"{match.group(1)}（{match.group(2)}）")
    preferred_plain = [row["drug"] for _index, row in preferred_rows]
    preferred = [abbreviated[d] for d in preferred_plain if d in abbreviated] + [
        d for d in preferred_plain if d not in abbreviated
    ]
    summary = (
        "经分析，可考虑优先选择的化疗方案有" + "、".join(preferred) + "。"
        if preferred
        else "经分析，未形成可优先选择的化疗方案。"
    )
    summary_list = "有" + "、".join(preferred) if preferred else "暂无"
    report_data.set_field("chemotherapy_summary_text", summary)

    irinotecan_rule = rule.get("irinotecan_safety") or {}
    if isinstance(irinotecan_rule, dict) and irinotecan_rule.get("enabled"):
        selectors = irinotecan_rule.get("selectors") or {}
        genotype_only = irinotecan_rule.get("interpretation_policy") == "genotype_only_pending_review"

        def genotype_for(selector_name: str) -> str:
            selector = selectors.get(selector_name) or {}
            expected_gene = str(selector.get("gene") or "").strip().upper()
            expected_site = str(selector.get("site") or "").strip().lower()
            values: List[str] = []
            for row in ctdrug_rows:
                drug = _ctdrug_value(row, ("药物", "Drug", "药物名称"))
                if "伊立替康" not in drug and "irinotecan" not in drug.lower():
                    continue
                gene = _ctdrug_value(row, ("检测基因", "Gene", "基因")).upper()
                site = _ctdrug_value(row, ("检测位点", "Site", "位点")).lower()
                if gene != expected_gene or site != expected_site:
                    continue
                genotype = _ctdrug_value(
                    row,
                    ("基因型", "Genotype", "genotype"),
                )
                if genotype and genotype not in values:
                    values.append(genotype)
            # Duplicate CtDrug rows are common. Conflicting calls must not be
            # collapsed into a patient-level dose statement.
            if genotype_only:
                if len(values) > 1:
                    return "冲突（" + "、".join(sorted(values)) + "）"
                if not values or values[0] in {"-", "--", "/", "未提供"}:
                    return "未提供"
                return _normalize_ctdrug_text(values[0], uncovered) if values else "未提供"
            return values[0] if len(values) == 1 else ""

        star28 = genotype_for("star28")
        star6 = genotype_for("star6")
        matched_rule = next(
            (
                item
                for item in irinotecan_rule.get("historical_rules") or []
                if isinstance(item, dict)
                and str(item.get("star28") or "").strip() == star28
                and str(item.get("star6") or "").strip() == star6
            ),
            None,
        )
        result = str(
            (matched_rule or {}).get("result")
            or irinotecan_rule.get("unsupported_result")
            or "UGT1A1分型未形成历史剂量建议"
        )
        dose_evaluation = str(
            (matched_rule or {}).get("dose_evaluation")
            or irinotecan_rule.get("unsupported_dose_evaluation")
            or "未形成剂量建议"
        )
        if genotype_only:
            result = (
                f"UGT1A1 *28（{selectors['star28']['site']}）：{star28}\n"
                f"UGT1A1 *6（{selectors['star6']['site']}）：{star6}"
            )
            dose_evaluation = str(irinotecan_rule.get("review_dose_evaluation")
                                  or "待医学复核；不自动给出剂量建议")
        drug_display = str(
            irinotecan_rule.get("drug_display") or "伊立替康剂量安全性"
        )
        report_data.set_field("ugt1a1_star28_genotype", star28 or "未提供")
        report_data.set_field("ugt1a1_star6_genotype", star6 or "未提供")
        report_data.set_table(
            "irinotecan_safety_rows",
            [
                {
                    "drug": drug_display,
                    "result": result,
                    "dose_evaluation": dose_evaluation,
                    "药物": drug_display,
                    "检测结果": result,
                    "剂量评价": dose_evaluation,
                }
            ],
        )
    report_data.set_table("chemotherapy_predictions", prediction_rows)
    report_data.set_table("chemotherapy_regimen_predictions", regimen_rows)
    report_data.set_table("chemotherapy_dosage_rows", dosage_rows)
    report_data.set_table(
        "chemotherapy_summary_rows",
        [{"summary": summary, "summary_list": summary_list, "化疗药物小结": summary}],
    )


def _build_targeted_drug_introductions(
    report_data: ReportData,
    *,
    max_items: Optional[int] = DRUG_DISPLAY_MAX_ITEMS,
) -> None:
    rows: List[Dict[str, str]] = []
    for tip in report_data.get_table("targeted_drug_tips") or []:
        if not isinstance(tip, dict):
            continue
        benefit = str(tip.get("benefit_drugs") or "--").strip()
        caution = str(tip.get("caution_drugs") or "--").strip()
        if benefit in {"", "--", "-"} and caution in {"", "--", "-"}:
            continue
        gene = str(tip.get("gene") or "").strip()
        locus = str(tip.get("variant_site") or tip.get("locus") or "").strip()
        def compact_drugs(value: str) -> str:
            items: List[str] = []
            for line in value.splitlines():
                clean = line.strip()
                if not clean or clean in {"--", "-"} or clean.startswith("【"):
                    continue
                if clean not in items:
                    items.append(clean)
            if max_items is not None and max_items > 0 and len(items) > max_items:
                omitted = len(items) - max_items
                items = [*items[:max_items], f"另{omitted}项详见第三部分"]
            return "、".join(items)

        benefit_text = compact_drugs(benefit)
        caution_text = compact_drugs(caution)
        if benefit_text and caution_text:
            drug_text = f"获益：{benefit_text}\n慎用：{caution_text}"
        else:
            drug_text = benefit_text or caution_text
        introduction = (
            "本条由病例变异与Panel登记药物知识匹配生成；"
            "具体适用性及证据等级待报告组审。"
        )
        rows.append(
            {
                "gene": gene,
                "variant_site": locus,
                "drug_name": drug_text,
                "introduction": introduction,
                "基因": gene,
                "变异位点": locus,
                "药物名称": drug_text,
                "药物介绍": introduction,
            }
        )
    report_data.set_table("targeted_drug_introductions", rows)


def enhance_report_data(
    report_data: ReportData,
    excel_data: ExcelDataSource,
    *,
    field_mapper: Optional[Any] = None,
    gene_knowledge_provider: Optional[GeneKnowledgeProvider] = None,
    base_path: Optional[str] = None,
    panel_id: Optional[str] = None,
    panel_config_path: Optional[str] = None,
    panel_package: Any = None,
) -> ReportData:
    """
    Enhance ReportData with template-specific fields for 358-gene panel.

    Adds:
    - variants (主表：只含重要基因的Ⅰ类、Ⅱ类 - 批注#3)
    - all_variants (全部变异，含Ⅲ类)
    - summary_variants (汇总表：含Ⅲ类但加标注 - 批注#19)
    - immune_positive_variants (免疫正相关 - 批注#12)
    - immune_negative_variants (免疫负相关)
    - immune_hyperprogression_variants (超进展相关)
    - undetected_genes
    - gene_knowledge_sections (基因诊疗知识章节 - 批注#20-35)
    - MSI summary fields
    - TMB summary fields

    Args:
        report_data: Existing ReportData from FieldMapper
        excel_data: Original Excel data
        field_mapper: Optional FieldMapper for drug lookup
        gene_knowledge_provider: Optional GeneKnowledgeProvider for gene knowledge
        base_path: Base path for loading knowledge databases

    Returns:
        Enhanced ReportData
    """
    from reportgen.panels.input_scope import scope_panel_excel

    excel_data = scope_panel_excel(excel_data, panel_package)
    # Load panel config (instance-based, no global mutation)
    pc = load_panel_config(
        base_path=base_path,
        panel_id=panel_id,
        config_path=panel_config_path,
        panel_package=panel_package,
        clinical_context=report_data.context,
        template_id=report_data.metadata.get("resolved_template_id", ""),
    )

    # Optional: leverage FieldMapper's knowledge base (targeted_drug_db) for drug tips
    drug_lookup: Optional[Callable[..., Tuple[str, str]]] = None
    targeted_drug_rules = load_targeted_drug_rule_context(
        panel_package,
        clinical_context=report_data.context,
    )
    targeted_status = "已启用"
    if targeted_drug_rules is not None and not targeted_drug_rules.get("enabled"):
        targeted_status = "未启用（待医学审核）"
    elif targeted_drug_rules and any(
        row.get("_clinical_context_block_reasons")
        for row in targeted_drug_rules.get("blocked_reviewed_variant_overrides", [])
    ):
        targeted_status = "已启用；部分规则待补全治疗上下文"
    report_data.set_field("targeted_drug_module_status", targeted_status)
    report_data.set_field(
        "chemotherapy_module_status",
        "已启用" if pc.chemotherapy_module_enabled else "未启用（待医学审核）",
    )
    report_data.set_field(
        "immune_module_status",
        "已启用" if pc.immune_module_enabled else "未启用（待医学审核）",
    )
    report_cancer_type = _norm_text(report_data.get_field("cancer_type"))
    if field_mapper is not None:
        try:
            lookup_fn = getattr(
                field_mapper, "_lookup_targeted_drugs_for_variant", None
            )
        except Exception:
            lookup_fn = None

        if callable(lookup_fn):

            def _drug_lookup(
                gene: str,
                c_hgvs: str,
                p_hgvs: str,
                gene_class: str,
                transcript: str,
            ) -> Tuple[str, str]:
                try:
                    lookup_kwargs = {
                        "c_point": c_hgvs,
                        "p_point": p_hgvs,
                        "variant_level": gene_class,
                        "cancer_type": report_cancer_type,
                    }
                    try:
                        lookup_parameters = inspect.signature(
                            lookup_fn
                        ).parameters
                    except (TypeError, ValueError):
                        lookup_parameters = {}
                    if "transcript" in lookup_parameters or any(
                        parameter.kind is inspect.Parameter.VAR_KEYWORD
                        for parameter in lookup_parameters.values()
                    ):
                        lookup_kwargs["transcript"] = transcript
                    if targeted_drug_rules is not None:
                        lookup_kwargs["targeted_drug_rules"] = targeted_drug_rules
                    benefit, caution, _ = lookup_fn(gene, **lookup_kwargs)
                    return (benefit or "--", caution or "--")
                except Exception:
                    return ("--", "--")

            drug_lookup = _drug_lookup

    # Panel 前置校验：筛选列与可接受值由当前 Panel 规则声明。缺列时
    # 必须跳过增强，不能回退到其他癌种的成员资格口径。
    filter_column = _resolve_panel_filter_column(excel_data, pc)
    if not filter_column:
        import logging
        logging.getLogger("reportgen").warning(
            "Variations 表缺少 Panel 声明的筛选列 %s，跳过增强逻辑",
            pc.variant_filter_columns,
        )
        return report_data

    # Build main variants table (批注#3: 只含重要基因的Ⅰ类、Ⅱ类)
    variants = build_variants_for_template(
        excel_data,
        filter_column=filter_column,
        drug_lookup=drug_lookup,
        panel_config=pc,
    )
    report_data.set_table("variants", variants)

    # Build all variants for summary (含Ⅲ类)
    all_variants = build_all_variants_for_template(
        excel_data,
        filter_column=filter_column,
        drug_lookup=drug_lookup,
        panel_config=pc,
    )
    report_data.set_table("all_variants", all_variants)

    # Refine the early module-level status against variants actually detected
    # in this case.  A context-blocked rule must not make every lung report look
    # incomplete; conversely, an exact event such as BRAF V600E must not be
    # shown as a bare zero while its required treatment context is still
    # missing or uncertain.
    if targeted_drug_rules and targeted_drug_rules.get("enabled"):
        blocked_detected = [
            row
            for row in targeted_drug_rules.get(
                "blocked_reviewed_variant_overrides", []
            )
            if _override_has_detected_variant(row, report_data)
        ]
        report_data.set_field(
            "targeted_drug_context_blocked_count",
            len(blocked_detected),
        )
        if blocked_detected:
            report_data.set_field(
                "targeted_drug_module_status",
                (
                    f"已识别{len(blocked_detected)}个精确用药候选；"
                    "请补齐肺癌治疗适应证上下文"
                ),
            )
        else:
            report_data.set_field("targeted_drug_module_status", "已启用")

    # Build summary variants (批注#19: Ⅲ类加"意义未明突变"标注)
    summary_variants = build_summary_variants(all_variants)
    report_data.set_table("summary_variants", summary_variants)

    # Build immune variants — reviewed final reports only use I/II class
    # variants for immune positive/negative summaries. III/unknown rows may
    # remain in full variant lists, but they must not trigger immune benefit
    # or resistance summaries.
    immune_variants = build_immune_variants(
        excel_data,
        filter_column=filter_column,
        filter_class_i_ii_only=True,
        drug_lookup=drug_lookup,
        panel_config=pc,
    )
    report_data.set_table("immune_positive_variants", immune_variants["positive"])
    report_data.set_table("immune_negative_variants", immune_variants["negative"])
    report_data.set_table(
        "immune_hyperprogression_variants", immune_variants["hyperprogression"]
    )

    # Generate formatted immune result strings for template (v8 template variables)
    # immune_positive_count: 正相关基因数量
    report_data.set_field("immune_positive_count", len(immune_variants["positive"]))

    # immune_positive_result: 正相关基因完整显示文本
    # Format: "检出（N个）\nGENE1：cHGVS，pHGVS\n..."
    report_data.set_field(
        "immune_positive_result",
        _derived_screen_result(report_data, format_immune_positive_result(immune_variants["positive"])),
    )

    # immune_positive_genes: 仅基因变异列表（不含"检出（N个）"前缀）
    # Format: "GENE1：cHGVS，pHGVS\nGENE2：cHGVS，pHGVS\n..."
    if immune_variants["positive"]:
        positive_genes_lines = []
        for v in immune_variants["positive"]:
            gene = v.get("gene", "")
            c_hgvs = v.get("cHGVS", "")
            p_hgvs = v.get("pHGVS", "")
            if p_hgvs and p_hgvs not in ("--", "*", ""):
                positive_genes_lines.append(f"{gene}：{c_hgvs}，{p_hgvs}")
            else:
                positive_genes_lines.append(f"{gene}：{c_hgvs}")
        pos_text = "\n".join(positive_genes_lines)
        report_data.set_field("immune_positive_genes", pos_text)
        # 同步到 FieldMapper 的变量名（模板使用 immuno_ 前缀）
        report_data.set_field(
            "immuno_positive_genes",
            f"检出（{len(immune_variants['positive'])}个）\n{pos_text}",
        )
    else:
        report_data.set_field("immune_positive_genes", "")
        report_data.set_field("immuno_positive_genes", _derived_screen_result(report_data, "未检出"))

    # immune_negative_result: 负相关基因结果 ("未检出" 或检出列表)
    neg_text = _derived_screen_result(
        report_data, format_immune_result(immune_variants["negative"], "negative")
    )
    report_data.set_field("immune_negative_result", neg_text)
    report_data.set_field("immuno_negative_genes", neg_text)

    # immune_hyperprogression_result: 超进展相关基因结果 ("未检出" 或检出列表)
    hyper_text = _derived_screen_result(
        report_data, format_immune_result(immune_variants["hyperprogression"], "hyperprogression")
    )
    report_data.set_field("immune_hyperprogression_result", hyper_text)
    report_data.set_field("immuno_hyperprogression_genes", hyper_text)

    # Statistics fields (v8 template variables)
    # total_variants_count: 总变异数（all_variants包含Ⅰ/Ⅱ/Ⅲ类）
    report_data.set_field("total_variants_count", len(all_variants))

    # Build undetected genes
    detected_genes = {v["gene"] for v in all_variants}
    undetected_genes = build_undetected_genes(detected_genes, panel_config=pc)
    report_data.set_table("undetected_genes", undetected_genes)

    # ====== T[5] NCCN 检测基因表 + T[6-8] 免疫基因表 动态填充 ======
    _build_nccn_and_immune_fields(
        report_data,
        all_variants,
        excel_data,
        panel_config=pc,
        panel_id=panel_id or "",
    )
    if not pc.immune_module_enabled:
        disabled_notice = "未启用（待医学审核）"
        for table_name in (
            "immune_positive_variants",
            "immune_negative_variants",
            "immune_hyperprogression_variants",
            "immune_positive_results",
            "immune_negative_results",
            "immune_hyperprogression_results",
        ):
            report_data.set_table(table_name, [])
        report_data.set_field("immune_positive_count", 0)
        report_data.set_field("immune_positive_result", disabled_notice)
        report_data.set_field("immune_negative_result", disabled_notice)
        report_data.set_field("immune_hyperprogression_result", disabled_notice)
        report_data.set_field("immune_positive_genes", "")
        report_data.set_field("immuno_positive_genes", disabled_notice)
        report_data.set_field("immuno_negative_genes", disabled_notice)
        report_data.set_field("immuno_hyperprogression_genes", disabled_notice)

    # 2.1/摘要表中的人工复核变异覆盖口径由 panel YAML 配置驱动。
    _patch_reviewed_variant_override_rows(report_data, pc)
    _build_targeted_drug_introductions(
        report_data,
        max_items=pc.drug_display_max_items,
    )

    # Lung comprehensive panels consume the same CtDrug source as the
    # historical final reports. Only the appendix is evidence-level filtered;
    # the compact summary/regimen tables remain deterministic source-derived
    # views of the full case sheet.
    _build_lung_chemotherapy_tables(report_data, excel_data, pc)

    # 2.2 来自 Panel 审核药物全集，不来自 CtDrug 全量药敏表。CRC358
    # 按报告组 2026-07-20 书面反馈所述候选口径，从全集中剔除已在最终
    # 2.1 获益/慎用列出现的药物；旧契约替代仍须在发布前确认。
    # 其他 Panel 仍保持既有 fixed 行为。
    existing_approved_rows = report_data.get_table("chemotherapy") or []
    dynamic_approved_rows = (
        pc.approved_drug_rows_display_mode == EXCLUDE_IF_LISTED_IN_PART2
    )
    if dynamic_approved_rows or not existing_approved_rows:
        approved_rows, suppressed_names, approved_total = (
            _select_crc_approved_drugs(
                pc,
                list(report_data.get_table("variants_2_1") or []),
            )
        )
        report_data.set_table("chemotherapy", approved_rows)
        report_data.set_field(
            "approved_drug_rows_display_mode",
            pc.approved_drug_rows_display_mode,
        )
        report_data.set_field("approved_drug_rows_total_count", approved_total)
        report_data.set_field(
            "approved_drug_rows_display_count", len(approved_rows)
        )
        report_data.set_field(
            "approved_drug_rows_suppressed_count", len(suppressed_names)
        )
        report_data.set_field(
            "approved_drug_rows_suppressed_names", suppressed_names
        )

    # MSI/TMB 字段由 FieldMapper 生成（终版口径）；此处仅做缺失兜底，避免覆盖
    for key, value in build_msi_summary(excel_data).items():
        cur = report_data.get_field(key)
        if cur is None or str(cur).strip() in {"", "--"}:
            report_data.set_field(key, value)

    # 对 MSI 必检项目（358/301基因+MSI），msi_status 为"未检测"时发出警告
    msi_val = str(report_data.get_field("msi_status") or "").strip()
    if msi_val in ("未检测", ""):
        import logging
        logging.getLogger("reportgen").warning(
            "msi_status 为 '%s'，但 358/301 基因+MSI 项目中 MSI 是必检项，"
            "请检查 Excel 中 Msisensor sheet 或 MSI状态 字段是否缺失",
            msi_val,
        )

    for key, value in build_tmb_summary(excel_data).items():
        cur = report_data.get_field(key)
        if cur is None or str(cur).strip() in {"", "--"}:
            report_data.set_field(key, value)

    # 若 CtDrug 汇总为空，但主表存在药物关联，回填 targeted_drug_tips（4列）
    try:
        existing_tips = report_data.get_table("targeted_drug_tips") or []
        if not existing_tips:
            backfilled = _fallback_targeted_drug_tips_from_variants(variants)
            if backfilled:
                report_data.set_table("targeted_drug_tips", backfilled)
    except Exception as e:
        import logging
        logging.getLogger("reportgen").warning(
            "靶向药物提示回填失败: %s", e
        )

    # 人工复核覆盖可能更新或补入 2.1/小结行；所有读者可见变异表必须在覆盖
    # 完成后重新套用同一个 VAF 顺序，不能让后补的 TP53/FLT3 固定落到表尾。
    for table_name in (
        "variants",
        "all_variants",
        "summary_variants",
        "immune_positive_variants",
        "immune_negative_variants",
        "immune_hyperprogression_variants",
        "variants_2_1",
        "targeted_drug_tips",
    ):
        rows = list(report_data.get_table(table_name) or [])
        if rows:
            report_data.set_table(
                table_name,
                _sort_rows_by_variant_order(rows, all_variants),
            )

    # 计数和品牌摘要必须来自最终已覆盖、已排序的 2.1 口径。
    variants_2_1_rows = report_data.get_table("variants_2_1") or []
    drug_related_source = variants_2_1_rows if variants_2_1_rows else variants
    from reportgen.core.case_result import fingerprint

    def record_ids(rows):
        return list(dict.fromkeys(
            fingerprint(identity) for row in rows
            if (identity := _row_variant_identity(row))[0]
        ))

    # Record identities before formatting suppresses repeated gene labels.
    # One variant can have multiple drug rows and appear in several immune tables.
    targeted = record_ids(row for row in drug_related_source if _has_drug_association(row))
    immune = record_ids(
        row for group in ("positive", "negative", "hyperprogression")
        for row in report_data.get_table(f"immune_{group}_variants")
    )
    sets = {
        "detected": record_ids(all_variants),
        "reportable": record_ids(variants),
        "detail_2_1": record_ids(drug_related_source),
        "targeted": targeted,
        "targeted_or_immune": list(dict.fromkeys(targeted + immune)),
    }
    report_data.metadata["variant_sets"] = sets
    report_data.set_field("drug_related_count", len(sets["targeted"]))
    report_data.set_field("targeted_or_immune_related_count", len(sets["targeted_or_immune"]))
    targeted_brand_summary, targeted_brand_warnings = (
        _build_targeted_drug_brand_summary_result(
            drug_related_source,
            base_path=base_path,
        )
    )
    report_data.set_field("targeted_drug_brand_summary", targeted_brand_summary)
    report_data.set_field(
        "targeted_drug_brand_warnings", targeted_brand_warnings
    )

    _compact_drug_display_tables(
        report_data,
        max_items=pc.drug_display_max_items,
        blank_repeated_gene=bool(pc.lung_guideline_drug_rows),
    )

    report_content_cfg = report_data.get_field("report_content")
    report_content_cfg = report_content_cfg if isinstance(report_content_cfg, dict) else {}

    def _select_part3_variants(scope: str, default_variants: List[Dict[str, str]]) -> List[Dict[str, str]]:
        scope_key = str(scope or "").strip().lower()
        if scope_key in {"summary", "summary_variants"}:
            return summary_variants
        if scope_key in {"all", "all_variants"}:
            return all_variants
        if scope_key in {"visible", "variants", "part2", "part2_variants"}:
            return variants
        return default_variants

    # Build gene knowledge sections (批注#20-35: 基因诊疗知识)
    if gene_knowledge_provider is not None:
        try:
            # Load knowledge base if not already loaded
            gene_knowledge_provider.load(base_path)

            # 第三部分解析范围由 settings.report_content 控制。默认仍支持只解析
            # 2.1 主表变异；本次 reviewed CRC 口径使用 summary_variants，包含
            # 第二维度汇总中展示的 III 类/非用药变异，但不扩展到全 panel。
            immune_variant_groups = [
                report_data.get_table("immune_positive_variants") or [],
                report_data.get_table("immune_negative_variants") or [],
                report_data.get_table("immune_hyperprogression_variants") or [],
            ]
            part3_variants = _sort_variants_by_grouped_vaf(
                _mark_therapy_associated_variants(
                    _select_part3_variants(
                        report_content_cfg.get("part3_variant_scope", "variants"),
                        variants,
                    ),
                    immune_variant_groups,
                )
            )
            reference_variants = _sort_variants_by_grouped_vaf(
                _select_part3_variants(
                    report_content_cfg.get("part3_reference_variant_scope", "variants"),
                    part3_variants,
                )
            )
            drug_variants = _sort_variants_by_grouped_vaf(
                _select_part3_variants(
                    report_content_cfg.get(
                        "part3_drug_variant_scope",
                        report_content_cfg.get("part3_variant_scope", "variants"),
                    ),
                    part3_variants,
                ),
            )
            expected_variant_keys: List[str] = []
            seen_expected_keys: Set[str] = set()
            provider_identity = getattr(
                gene_knowledge_provider,
                "variant_identity_key",
                None,
            )

            def _part3_identity(variant: Dict[str, Any]) -> str:
                if callable(provider_identity):
                    key = str(provider_identity(variant) or "").strip()
                    if key:
                        return key
                gene = re.sub(
                    r"\s+",
                    "",
                    _norm_text(variant.get("gene")),
                ).upper()
                c_hgvs = re.sub(
                    r"\s+",
                    "",
                    _norm_text(
                        variant.get("cHGVS") or variant.get("c_hgvs")
                    ),
                ).upper()
                p_hgvs = re.sub(
                    r"\s+",
                    "",
                    _norm_text(
                        variant.get("pHGVS") or variant.get("p_hgvs")
                    ),
                ).upper()
                event = re.sub(
                    r"\s+",
                    "",
                    _norm_text(
                        variant.get("event")
                        or variant.get("mutation_type")
                        or variant.get("variant_type")
                        or variant.get("locus")
                    ),
                ).upper()
                if not gene:
                    return ""
                return f"{gene}|{c_hgvs or '<NO_C>'}|{p_hgvs}|{event}"

            for variant in part3_variants:
                variant_key = _part3_identity(variant)
                if variant_key and variant_key not in seen_expected_keys:
                    seen_expected_keys.add(variant_key)
                    expected_variant_keys.append(variant_key)
            report_data.set_field(
                "part3_expected_variant_keys",
                expected_variant_keys,
            )
            report_data.set_field(
                "part3_expected_variant_count",
                len(expected_variant_keys),
            )
            knowledge_cancer_type = report_cancer_type or (
                "结直肠癌" if str(panel_id or "").startswith("crc_") else ""
            )
            gene_knowledge_sections = (
                gene_knowledge_provider.build_all_gene_knowledge_sections(
                    variants=part3_variants,
                    cancer_type=knowledge_cancer_type,
                )
            )
            report_data.set_table("gene_knowledge_sections", gene_knowledge_sections)
            domain_coverage_builder = getattr(
                gene_knowledge_provider,
                "build_gene_domain_coverage",
                None,
            )
            if (
                str(panel_id or "").strip() == "crc_358_msi"
                and callable(domain_coverage_builder)
            ):
                report_data.set_field(
                    "gene_domain_coverage",
                    domain_coverage_builder(gene_knowledge_sections),
                )
            rendered_variant_keys: List[str] = []
            for index, section in enumerate(gene_knowledge_sections):
                rendered_key = str(
                    section.get("source_variant_key") or ""
                ).strip()
                if not rendered_key:
                    rendered_key = _part3_identity(section)
                if not rendered_key and index < len(expected_variant_keys):
                    # Compatibility for small duck-typed test/custom providers
                    # that return ordered sections without source metadata.
                    rendered_key = expected_variant_keys[index]
                if rendered_key:
                    rendered_variant_keys.append(rendered_key)
            report_data.set_field(
                "part3_rendered_variant_keys",
                rendered_variant_keys,
            )
            report_data.set_field(
                "part3_rendered_variant_count",
                len(rendered_variant_keys),
            )

            # Build drug analysis sections (用药提示解析)
            # Follow the configured Part 3 scope so drug text stays aligned with
            # the variants actually rendered in the reviewed Part 3 section.
            drug_analysis_sections = (
                gene_knowledge_provider.build_drug_analysis_sections(
                    variants=drug_variants
                )
            )

            # Some lung historical-final rows are deliberately absent from the
            # generic drug KB. For exact events with an explicitly registered
            # historical source, retain a small review-only Part-3 bridge so a
            # visible Part-2 drug row is not left without its event and source
            # trail. This does not generalize the source to other variants.
            pending_policy = (
                targeted_drug_rules.get("gene_level_review_pending")
                if isinstance(targeted_drug_rules, dict)
                else None
            )
            pending_fallbacks = (
                pending_policy.get("fallback_overrides")
                if isinstance(pending_policy, dict)
                and isinstance(pending_policy.get("fallback_overrides"), dict)
                else {}
            )
            reviewed_overrides = (
                targeted_drug_rules.get("reviewed_variant_overrides") or []
                if isinstance(targeted_drug_rules, dict)
                else []
            )

            def _source_reference_labels(raw_refs: Any) -> List[str]:
                labels: List[str] = []
                for raw_ref in raw_refs or []:
                    if isinstance(raw_ref, str):
                        label = raw_ref.strip()
                    elif isinstance(raw_ref, dict):
                        ref_type = str(raw_ref.get("type") or "").strip().lower()
                        ref_id = str(raw_ref.get("id") or "").strip()
                        if ref_type == "pubmed" and ref_id:
                            label = f"PMID:{ref_id}"
                        elif ref_type in {"clinical_trial", "clinicaltrials"}:
                            label = ref_id
                        else:
                            label = ""
                    else:
                        label = ""
                    if label and label not in labels:
                        labels.append(label)
                return labels

            def _visible_drug_text(value: Any) -> str:
                return "\n".join(
                    line.strip()
                    for line in str(value or "").splitlines()
                    if line.strip() and not line.strip().startswith("【")
                )

            covered_drug_genes = {
                str(section.get("gene") or "").strip().upper()
                for section in drug_analysis_sections
                if isinstance(section, dict)
            }
            for variant in drug_variants:
                gene = str(variant.get("gene") or "").strip().upper()
                if not gene or gene in covered_drug_genes:
                    continue
                c_hgvs = str(variant.get("cHGVS") or "").strip()
                p_hgvs = str(variant.get("pHGVS") or "").strip()
                benefit = _visible_drug_text(variant.get("benefit_drugs"))
                caution = _visible_drug_text(variant.get("caution_drugs"))
                if not benefit and not caution:
                    continue

                source_refs: List[str] = []
                fallback = pending_fallbacks.get(gene) or {}
                historical_event = (
                    fallback.get("part3_historical_event")
                    if isinstance(fallback, dict)
                    else None
                )
                if isinstance(historical_event, dict):
                    event_c = str(historical_event.get("c_hgvs") or "").strip()
                    event_p = str(historical_event.get("p_hgvs") or "").strip()
                    if event_c == c_hgvs and event_p == p_hgvs:
                        source_refs = _source_reference_labels(
                            historical_event.get("source_refs")
                        )

                if not source_refs:
                    for override in reviewed_overrides:
                        if not isinstance(override, dict):
                            continue
                        if str(override.get("gene") or "").strip().upper() != gene:
                            continue
                        if str(override.get("c_hgvs") or "").strip() != c_hgvs:
                            continue
                        override_p = str(override.get("p_hgvs") or "").strip()
                        if override_p and override_p != p_hgvs:
                            continue
                        source_refs = _source_reference_labels(
                            override.get("source_refs")
                        )
                        break
                if not source_refs:
                    continue

                build_lead = getattr(
                    getattr(gene_knowledge_provider, "_mutation_desc_gen", None),
                    "build_variant_lead",
                    None,
                )
                lead = (
                    build_lead(gene, c_hgvs, p_hgvs)
                    if callable(build_lead)
                    else ""
                )
                if not lead:
                    locus = f"{c_hgvs}，{p_hgvs}" if p_hgvs else c_hgvs
                    lead = f"该样本检出{gene}基因{locus}变异。"
                drug_name = benefit or caution
                direction = "benefit" if benefit else "caution"
                drug_analysis_sections.append(
                    {
                        "gene": gene,
                        "c_hgvs": c_hgvs,
                        "p_hgvs": p_hgvs,
                        "variant": (
                            f"{c_hgvs}，{p_hgvs}" if p_hgvs else c_hgvs
                        ),
                        "drug_name": f"{drug_name}\n【待报告组审】",
                        "drug_type": direction,
                        "drug_type_cn": (
                            "潜在获益药物" if direction == "benefit" else "慎用药物"
                        ),
                        "relation": (
                            f"{lead}上述药物类别来自配套历史终版的事件块转录，"
                            "当前仅作为报告组评审内容展示。"
                        ),
                        "clinical": (
                            "历史终版事件块登记参考标识（非药物逐项对应）："
                            + "、".join(source_refs)
                            + "。上述药物类别、证据等级及病例级适用性待报告组审。"
                        ),
                    }
                )
                covered_drug_genes.add(gene)
            report_data.set_table("drug_analysis_sections", drug_analysis_sections)

            # 拆分为获益/负相关两组（模板中分别循环）
            drug_benefit_sections = [
                ds for ds in drug_analysis_sections if ds.get("drug_type") == "benefit"
            ]
            drug_caution_sections = [
                ds for ds in drug_analysis_sections if ds.get("drug_type") == "caution"
            ]
            drug_research_sections = [
                ds for ds in drug_analysis_sections if ds.get("drug_type") == "research"
            ]
            report_data.set_table("drug_benefit_sections", drug_benefit_sections)
            report_data.set_table("drug_caution_sections", drug_caution_sections)
            report_data.set_table("drug_research_sections", drug_research_sections)
            consistency_builder = getattr(
                gene_knowledge_provider,
                "build_drug_analysis_consistency",
                None,
            )
            # The exact Part-2/Part-3 identity contract is currently defined
            # only for CRC358.  CRC301 still uses the shared legacy narrative
            # layout, whose sections do not carry exact variant identities;
            # enforcing the CRC358 gate there would turn every valid CRC301
            # report into a false failure.
            if (
                str(panel_id or "").strip() == "crc_358_msi"
                and callable(consistency_builder)
            ):
                # Every CRC358 Part-2 drug row is a runtime contract: a row
                # without matching Part-3 analysis is unsafe regardless of
                # whether its medical prose has already been migrated into a
                # reviewed overlay.  Migration completeness is tracked
                # separately below so legacy debt stays visible.
                report_data.set_field(
                    "drug_analysis_consistency",
                    consistency_builder(
                        drug_variants,
                        drug_analysis_sections,
                    ),
                )
                contract_coverage_builder = getattr(
                    gene_knowledge_provider,
                    "build_drug_analysis_contract_coverage",
                    None,
                )
                if callable(contract_coverage_builder):
                    report_data.set_field(
                        "drug_analysis_contract_coverage",
                        contract_coverage_builder(drug_variants),
                    )

            # Build references (参考文献) — follows configured Part 3 scope.
            references = gene_knowledge_provider.build_all_references_flat(
                variants=reference_variants, max_per_gene=5
            )
            report_data.set_table("references", references)
            report_data.set_table("gene_references", references)  # 模板中引用名

            # 全局"引用标识→文献全文"映射：供 rebuild_references 处理器按正文
            # 实际引用（含静态附录章节）重建 5.参考文献，确保每个被引 PMID/NCT
            # 都有对应文献条目。
            try:
                report_data.set_field(
                    "reference_lookup",
                    gene_knowledge_provider.build_reference_lookup(),
                )
            except Exception as _ref_err:  # pragma: no cover - defensive
                import logging

                logging.getLogger("reportgen").warning(
                    "构建参考文献映射失败（不阻断）: %s", _ref_err
                )

            # Also provide grouped references by gene
            references_by_gene = gene_knowledge_provider.build_references(
                variants=reference_variants, max_per_gene=5
            )
            report_data.set_table("references_by_gene", references_by_gene)

        except Exception as e:
            import logging
            logging.getLogger("reportgen").warning(
                "基因知识章节构建失败（不阻断报告生成）: %s", e
            )

    # 所有规则、覆盖和知识匹配均使用原始 HGVS；到此才做显示规范化，确保
    # c.1291delA 等仍可精确命中，而 Word 中统一显示为 c.1291del。
    _normalize_report_hgvs_display(report_data)
    return report_data


def _fallback_targeted_drug_tips_from_variants(
    variants: List[Dict[str, str]],
) -> List[Dict[str, str]]:
    """Build 4-column targeted drug tips from variants table as a fallback.

    Mapping expects columns: gene, variant_site, benefit_drugs, caution_drugs.
    We'll derive them from variant entries prepared for the aligned template.
    """
    rows: List[Dict[str, str]] = []
    for v in variants:
        gene = (v.get("gene") or v.get("Gene") or "").strip()
        c_hgvs = (v.get("cHGVS") or v.get("locus") or v.get("variant") or "").strip()
        benefit = v.get("benefit_drugs") or "--"
        caution = v.get("caution_drugs") or "--"
        # 仅在存在任一药物关联时输出（避免空行）
        if (
            gene
            and c_hgvs
            and ((benefit and benefit != "--") or (caution and caution != "--"))
        ):
            rows.append(
                {
                    "gene": str(gene),
                    "variant_site": str(c_hgvs),
                    "benefit_drugs": str(benefit),
                    "caution_drugs": str(caution),
                }
            )
    return rows
