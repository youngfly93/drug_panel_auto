#!/usr/bin/env python3
# 步骤: 多癌种扩展 Panel draft 模板蒸馏与契约包生成
# 上游: .work/panel-expansion-20261130/phase0_private_exemplars.json、历史终版母版
# 输出: panels/<panel_id>/{panel.yaml,qa.yaml,rules/*,templates/<panel_id>_draft_v1.docx}
# 种子: 无（确定性 OOXML 清洗与变量化；不含任何病例原文或患者隐私）
# ruff: noqa: E402
"""Distil historical exemplars for Wave 1/2/3 expansion panels into PII-free draft packages.

Every built package is strictly marked ``status: draft`` with the visible
non-clinical review banner and zero hardcoded patient/variant literals (verified
via ``scan_hardcoded_literals``). Patient source paths remain exclusively under
gitignored ``.work/``.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from zipfile import ZIP_DEFLATED, ZipFile

import yaml
from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt, RGBColor
from docx.text.paragraph import Paragraph
from jsonschema import Draft7Validator
from lxml import etree

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from scripts.build_lung588_historical_golden_template import _prune_unreferenced_images
from scripts.build_lung588_template import _normalize_zip_metadata
from scripts.repair_docx_relationships import repair_docx
from scripts.scan_hardcoded_literals import (
    RE_CHGVS as SCAN_RE_CHGVS,
    RE_PHGVS as SCAN_RE_PHGVS,
    scan_docx,
)
from scripts.variableize_golden_template import (
    clone_row_xml,
    insert_row_xml,
    remove_paragraph,
    remove_row_at,
    replace_cell_text,
    replace_paragraph_text,
    set_loop_marker_row,
    table_row_count,
)

REVIEW_NOTICE = (
    "报告组评审草稿（非临床交付）：本稿仅用于产品工程验证；"
    "尚未完成真实同案历史对照及报告组医学复核。"
)

LABEL_TO_FIELD: dict[str, str] = {
    "姓名": "patient_name",
    "患者姓名": "patient_name",
    "性别": "gender",
    "年龄": "age",
    "样本类型": "sample_type",
    "样本编号": "sample_id",
    "样本条形码": "sample_id",
    "项目编码": "sample_id",
    "报告编号": "report_number",
    "报告编码": "report_number",
    "临床诊断": "clinical_diagnosis",
    "癌症类型": "clinical_diagnosis",
    "肿瘤类型": "clinical_diagnosis",
    "检测项目": "project_name",
    "送检单位": "hospital",
    "送检医院": "hospital",
    "送检医生": "doctor_name",
    "联系方式": "phone",
    "报告时间": "report_date",
    "报告日期": "report_date",
    "送检日期": "receive_date",
    "收样日期": "receive_date",
    "样本接收日期": "receive_date",
    "样本采集日期": "collection_date",
    "取材手段": "sampling_method",
    "取材部位": "sample_site",
    "采样部位": "sample_site",
    "既往用药史": "treatment_history",
    "家族史": "family_history",
    "检测方法": "detection_method",
}

CHEMO_HEADER_TO_VAR: tuple[tuple[str, str], ...] = (
    ("顺铂", "drug_shunbo"),
    ("卡铂", "drug_kabo"),
    ("奥沙利铂", "drug_aoshalibo"),
    ("铂类", "drug_boleihuahewu"),
    ("甲氨蝶呤", "drug_jiaandieling"),
    ("紫杉醇", "drug_zishanchun"),
    ("异环磷酰胺", "drug_yihuanlinyanan"),
    ("环磷酰胺", "drug_huanlinyanan"),
    ("伊立替康", "drug_yilitikang"),
    ("依托泊苷", "drug_yituopogan"),
    ("达卡巴嗪", "drug_dakabazuo"),
    ("蒽环类", "drug_genhuanlei"),
    ("博来霉素", "drug_bolaimeisin"),
    ("卡培他滨", "drug_kaipeibaibin"),
    ("5-fu", "drug_fluorouracil"),
    ("氟嘧啶", "drug_fluorouracil"),
    ("氟尿嘧啶", "drug_fluorouracil"),
    ("吉西他滨", "drug_jixitabin"),
    ("多西他赛", "drug_duoxitasai"),
    ("培美曲塞", "drug_peimeiqusai"),
    ("长春", "drug_changchunjianlei"),
    ("米托蒽醌", "drug_mituogenquan"),
    ("塞替派", "drug_sananliulin"),
    ("美法仑", "drug_mafalan"),
    ("替加氟", "drug_tegafur"),
    ("替吉奥", "drug_tegafur"),
    ("阿糖胞苷", "drug_atangbaoyin"),
    ("来曲唑", "drug_letrozole_anastrozole"),
    ("阿那曲唑", "drug_letrozole_anastrozole"),
    ("地塞米松", "drug_disaimisong"),
    ("泼尼松", "drug_qiangdesong"),
    ("强的松", "drug_qiangdesong"),
    ("他莫昔芬", "drug_tamoxifen"),
    ("依西美坦", "drug_yiximeitang"),
    ("伊达比星", "drug_yidabixing"),
)

QC_METRIC_FIELDS: tuple[tuple[str, str], ...] = (
    ("肿瘤细胞含量", "tumor_content"),
    ("dna总量", "dna_amount"),
    ("平均测序深度", "avg_depth"),
    ("平均深度", "avg_depth"),
    ("文库多样性", "library_diversity"),
    ("插入片段", "insert_size"),
    ("序列回贴", "mapping_rate"),
    ("回贴比率", "mapping_rate"),
    ("比对率", "mapping_rate"),
    ("q30", "q30"),
    ("覆盖度", "coverage_pct"),
    ("均一性", "uniformity_pct"),
    ("核酸提取", "qc_extraction_status"),
    ("文库构建", "qc_library_status"),
    ("上机测序", "qc_sequencing_status"),
    ("数据分析", "qc_analysis_status"),
)

# Regexes matching residual patient/variant literals (aligned with scan_hardcoded_literals.py)
RE_DEBUG_DIGITS = re.compile(r"(?<!\d)(?:3{5,}|9{6,})(?!\d)")
RE_SAMPLE_ID = re.compile(r"\b(?:ML[A-Z]{1,3}|LZ|JY|SH|BJ|GZ|WH|NJ|CD|HZ|SZ)[0-9]{5,12}\b", re.I)
RE_DATE_ISO = re.compile(r"\b20[12]\d[-/.年]\d{1,2}[-/.月]\d{1,2}日?\b")
RE_DATE_COMPACT = re.compile(r"\b20[12]\d(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\b")
RE_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
RE_CHGVS = re.compile(
    r"c\.\s*-?\d+(?:[+-]\d+)?(?:_-?\d+(?:[+-]\d+)?)?(?:[ACGT]+>[ACGT]+|del[ACGT0-9]*|ins[ACGT0-9]*|dup[ACGT0-9]*|inv[ACGT0-9]*)",
    re.I,
)
RE_PHGVS = re.compile(
    r"p\.\s*(?:\(?[A-Z][a-z]{0,2}\d+(?:_[A-Z][a-z]{0,2}\d+)?(?:[A-Z][a-z]{0,2}|\*|fs\*?\d*|del[A-Za-z0-9]*|ins[A-Za-z0-9]*|dup[A-Za-z0-9]*|ext\*?\d*)\)?)",
)
RE_RSID = re.compile(r"\brs\d{3,10}\b", re.I)
RE_HLA_ALLELE = re.compile(r"\bHLA-[ABC]\*\d{2}:\d{2,3}\b", re.I)
RE_GENE_SYMBOL = re.compile(r"^(?:[A-Z][A-Z0-9-]{1,14}|C\d+orf\d+)$")
RE_BARE_AA_CHANGE = re.compile(r"\b[A-Z]\d{1,4}(?:[A-Z]|fs\*\d+|\*)\b")


@dataclass(frozen=True)
class PanelSpec:
    panel_id: str
    display_name: str
    wave: int
    family: str
    cancer_scope: str  # crc | ovarian | gastric | lung | pan_solid
    gene_count: int
    has_pdl1: bool = False
    has_msi: bool = True
    has_hrd: bool = False
    aliases: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    regex_pattern: str = ""
    priority: int = 25
    cross_cancer_terms: tuple[str, ...] = ()


PANEL_SPECS: dict[str, PanelSpec] = {
    # ---------------- Wave 1 ----------------
    "crc_35_msi": PanelSpec(
        panel_id="crc_35_msi",
        display_name="结直肠癌35基因+MSI",
        wave=1,
        family="crc_small_panel",
        cancer_scope="crc",
        gene_count=35,
        has_msi=True,
        aliases=("crc_35_msi", "crc_35", "结直肠癌35基因+MSI", "肠癌35基因"),
        keywords=("结直肠癌35基因", "35基因+MSI", "肠癌35基因"),
        regex_pattern=r"(?:结直肠癌|肠癌).*35\s*基因|35\s*基因.*MSI",
        priority=25,
    ),
    "crc_20_msi": PanelSpec(
        panel_id="crc_20_msi",
        display_name="结直肠癌靶向20基因+MSI",
        wave=1,
        family="crc_small_panel",
        cancer_scope="crc",
        gene_count=20,
        has_msi=True,
        aliases=("crc_20_msi", "crc_20", "结直肠癌靶向20基因+MSI", "肠癌20基因"),
        keywords=("结直肠癌靶向20基因", "结直肠癌20基因", "肠癌20基因"),
        regex_pattern=r"(?:结直肠癌|肠癌).*20\s*基因|20\s*基因.*MSI",
        priority=25,
    ),
    "ovarian_hrd": PanelSpec(
        panel_id="ovarian_hrd",
        display_name="卵巢癌HRD基因检测",
        wave=1,
        family="ovarian_hrd",
        cancer_scope="ovarian",
        gene_count=135,
        has_msi=True,
        has_hrd=True,
        aliases=("ovarian_hrd", "卵巢癌HRD", "同源重组修复缺陷HRD"),
        keywords=("卵巢癌HRD", "HRD基因检测", "同源重组修复缺陷"),
        regex_pattern=r"(?:卵巢癌.*HRD|HRD.*(?:58基因|BRCA|检测))",
        priority=35,
        cross_cancer_terms=("结直肠癌", "结肠癌", "直肠癌", "非小细胞肺癌", "肺腺癌"),
    ),
    # ---------------- Wave 2 ----------------
    "gastric_108_msi": PanelSpec(
        panel_id="gastric_108_msi",
        display_name="胃癌108基因+MSI",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="gastric",
        gene_count=108,
        has_msi=True,
        aliases=("gastric_108_msi", "胃癌108基因+MSI", "胃癌108基因"),
        keywords=("胃癌108基因", "108基因+MSI"),
        regex_pattern=r"胃癌.*108\s*基因|108\s*基因.*MSI",
        priority=28,
        cross_cancer_terms=("结直肠癌", "结肠癌", "直肠癌", "非小细胞肺癌"),
    ),
    "gastric_358_msi": PanelSpec(
        panel_id="gastric_358_msi",
        display_name="胃癌358基因+MSI",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="gastric",
        gene_count=358,
        has_msi=True,
        aliases=("gastric_358_msi", "胃癌358基因+MSI", "胃癌358基因"),
        keywords=("胃癌358基因",),
        regex_pattern=r"胃癌.*358\s*基因",
        priority=28,
        cross_cancer_terms=("结直肠癌", "结肠癌", "直肠癌", "非小细胞肺癌"),
    ),
    "crc_166_msi": PanelSpec(
        panel_id="crc_166_msi",
        display_name="结直肠癌166基因+MSI",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="crc",
        gene_count=166,
        has_msi=True,
        aliases=("crc_166_msi", "结直肠癌166基因+MSI", "肠癌166基因"),
        keywords=("结直肠癌166基因", "166基因+MSI"),
        regex_pattern=r"(?:结直肠癌|肠癌).*166\s*基因|166\s*基因.*MSI",
        priority=26,
    ),
    "crc_208_msi": PanelSpec(
        panel_id="crc_208_msi",
        display_name="结直肠癌208基因+MSI",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="crc",
        gene_count=208,
        has_msi=True,
        aliases=("crc_208_msi", "结直肠癌208基因+MSI", "肠癌208基因"),
        keywords=("结直肠癌208基因", "208基因+MSI"),
        regex_pattern=r"(?:结直肠癌|肠癌).*208\s*基因|208\s*基因.*MSI",
        priority=26,
    ),
    "solid_733_msi": PanelSpec(
        panel_id="solid_733_msi",
        display_name="泛实体瘤733基因+MSI",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="pan_solid",
        gene_count=733,
        has_pdl1=False,
        has_msi=True,
        aliases=("solid_733_msi", "733基因+MSI", "泛癌种733基因"),
        keywords=("733基因+MSI", "733基因"),
        regex_pattern=r"733\s*基因(?!.*PD[\s-]*L1)",
        priority=26,
    ),
    "solid_733_pdl1_msi": PanelSpec(
        panel_id="solid_733_pdl1_msi",
        display_name="泛实体瘤733基因+PD-L1+MSI",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="pan_solid",
        gene_count=733,
        has_pdl1=True,
        has_msi=True,
        aliases=("solid_733_pdl1_msi", "733基因+PD-L1+MSI"),
        keywords=("733基因+PD-L1", "733基因+PD-L1+MSI"),
        regex_pattern=r"733\s*基因.*PD[\s-]*L1",
        priority=30,
    ),
    "solid_1350": PanelSpec(
        panel_id="solid_1350",
        display_name="泛实体瘤1350基因",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="pan_solid",
        gene_count=1350,
        has_pdl1=False,
        has_msi=True,
        aliases=("solid_1350", "1350基因"),
        keywords=("1350基因",),
        regex_pattern=r"1350\s*基因(?!.*PD[\s-]*L1)",
        priority=26,
    ),
    "solid_1350_pdl1_msi": PanelSpec(
        panel_id="solid_1350_pdl1_msi",
        display_name="泛实体瘤1350基因+PD-L1+MSI",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="pan_solid",
        gene_count=1350,
        has_pdl1=True,
        has_msi=True,
        aliases=("solid_1350_pdl1_msi", "1350基因+PD-L1+MSI"),
        keywords=("1350基因+PD-L1", "1350基因+PD-L1+MSI"),
        regex_pattern=r"1350\s*基因.*PD[\s-]*L1",
        priority=30,
    ),
    "solid_588": PanelSpec(
        panel_id="solid_588",
        display_name="泛实体瘤588基因",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="pan_solid",
        gene_count=588,
        has_pdl1=False,
        has_msi=True,
        aliases=("solid_588", "泛癌种588基因"),
        keywords=("实体瘤588基因", "泛癌种588基因"),
        regex_pattern=r"(?:实体瘤|泛癌种|肝癌|胰腺癌|胆管癌|胆囊癌|乳腺癌|食管癌|神经内分泌).*588\s*基因(?!.*PD[\s-]*L1)",
        priority=45,
    ),
    "solid_588_pdl1": PanelSpec(
        panel_id="solid_588_pdl1",
        display_name="泛实体瘤588基因+PD-L1",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="pan_solid",
        gene_count=588,
        has_pdl1=True,
        has_msi=True,
        aliases=("solid_588_pdl1", "泛癌种588基因+PD-L1"),
        keywords=("实体瘤588基因+PD-L1", "泛癌种588基因+PD-L1"),
        regex_pattern=r"(?:实体瘤|泛癌种|肝癌|胰腺癌|胆管癌|胆囊癌|乳腺癌|食管癌|神经内分泌).*588\s*基因.*PD[\s-]*L1",
        priority=48,
    ),
    "solid_150": PanelSpec(
        panel_id="solid_150",
        display_name="泛实体瘤150基因",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="pan_solid",
        gene_count=150,
        has_pdl1=False,
        has_msi=True,
        aliases=("solid_150", "150基因", "实体瘤150基因"),
        keywords=("150基因",),
        regex_pattern=r"(?:^|\D)150\s*基因",
        priority=25,
    ),
    "lung_158_pdl1": PanelSpec(
        panel_id="lung_158_pdl1",
        display_name="肺癌158基因+PD-L1",
        wave=2,
        family="pan_solid_big_panel",
        cancer_scope="lung",
        gene_count=158,
        has_pdl1=True,
        has_msi=True,
        aliases=("lung_158_pdl1", "肺癌158基因+PD-L1", "肺癌158基因"),
        keywords=("肺癌158基因", "158基因+PD-L1"),
        regex_pattern=r"(?:肺癌.*158\s*基因|158\s*基因.*PD[\s-]*L1)",
        priority=28,
        cross_cancer_terms=("结直肠癌", "结肠癌", "直肠癌", "大肠癌"),
    ),
    # ---------------- Wave 3 ----------------
    "solid_66_pdl1": PanelSpec(
        panel_id="solid_66_pdl1",
        display_name="泛实体瘤66基因+PD-L1",
        wave=3,
        family="pan_solid_small_panel",
        cancer_scope="pan_solid",
        gene_count=66,
        has_pdl1=True,
        has_msi=True,
        aliases=("solid_66_pdl1", "66基因+PD-L1"),
        keywords=("66基因+PD-L1",),
        regex_pattern=r"66\s*基因.*PD[\s-]*L1",
        priority=28,
    ),
    "solid_66": PanelSpec(
        panel_id="solid_66",
        display_name="泛实体瘤66基因",
        wave=3,
        family="pan_solid_small_panel",
        cancer_scope="pan_solid",
        gene_count=66,
        has_pdl1=False,
        has_msi=True,
        aliases=("solid_66", "66基因"),
        keywords=("66基因",),
        regex_pattern=r"(?:^|\D)66\s*基因(?!.*PD[\s-]*L1)",
        priority=24,
    ),
    "lung_20": PanelSpec(
        panel_id="lung_20",
        display_name="肺癌20基因",
        wave=3,
        family="pan_solid_small_panel",
        cancer_scope="lung",
        gene_count=20,
        has_pdl1=False,
        has_msi=False,
        aliases=("lung_20", "肺癌20基因"),
        keywords=("肺癌20基因",),
        regex_pattern=r"肺癌.*20\s*基因",
        priority=26,
        cross_cancer_terms=("结直肠癌", "结肠癌", "直肠癌", "大肠癌"),
    ),
    "solid_6": PanelSpec(
        panel_id="solid_6",
        display_name="泛实体瘤6基因",
        wave=3,
        family="pan_solid_small_panel",
        cancer_scope="pan_solid",
        gene_count=6,
        has_pdl1=False,
        has_msi=True,
        aliases=("solid_6", "6基因", "实体瘤6基因"),
        keywords=("6基因+MSI", "实体瘤6基因"),
        regex_pattern=r"(?:^|\D)6\s*基因(?:检测|\+MSI|\+PD)",
        priority=24,
    ),
}


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compact(val: str) -> str:
    return re.sub(r"[\s：:（）()\-*]", "", str(val or "")).lower()


def unique_row_cells(row) -> list[Any]:
    seen: set[int] = set()
    out = []
    for cell in row.cells:
        cid = id(cell._tc)
        if cid not in seen:
            seen.add(cid)
            out.append(cell)
    return out


def jfield(name: str, default: str = "未提供") -> str:
    return "{{ " + name + f" | default('{default}', true)" + " }}"


def extract_seed_pii_tokens(doc: Document, source_path: Path) -> set[str]:
    """Discover patient identity tokens from the exemplar so 100% can be scrubbed."""
    tokens: set[str] = set()
    # 1. From filename prefix (e.g. "姓名-癌种-产品-样本号-终版.docx")
    stem = source_path.stem
    parts = re.split(r"[-—_－\s]+", stem)
    if parts:
        first = parts[0].strip()
        # Strip leading dates or numbers
        first_clean = re.sub(r"^[0-9.]+", "", first).strip()
        if 2 <= len(first_clean) <= 4 and re.fullmatch(r"[\u4e00-\u9fff]{2,4}", first_clean):
            tokens.add(first_clean)
    for m in RE_SAMPLE_ID.findall(stem):
        tokens.add(m)
        tokens.add(m.upper())
        tokens.add(m.lower())

    # 2. From basic info table(s)
    for tbl in doc.tables[:3]:
        for row in tbl.rows:
            cells = unique_row_cells(row)
            for idx, cell in enumerate(cells):
                lbl = re.sub(r"[\s：:]", "", cell.text)
                if lbl in {"姓名", "患者姓名", "样本编号", "项目编码", "报告编号", "报告编码", "送检单位", "送检医院", "送检医生", "联系方式", "送检日期", "报告日期", "报告时间", "样本接收日期", "样本采集日期"}:
                    if idx + 1 < len(cells):
                        val = cells[idx + 1].text.strip()
                        if val and val not in {"未提供", "--", "男", "女", "组织", "血液", "未知", "/"}:
                            if len(val) >= 2:
                                tokens.add(val)
                            # Also capture sub-IDs inside compound values
                            for m in RE_SAMPLE_ID.findall(val):
                                tokens.add(m)

    # 3. Scan header/footer & first 40 cover paragraphs for sample IDs / dates
    for p in doc.paragraphs[:60]:
        for m in RE_SAMPLE_ID.findall(p.text):
            tokens.add(m)
        for m in RE_PHONE.findall(p.text):
            tokens.add(m)

    return {t for t in tokens if len(t.strip()) >= 2}


def extract_panel_gene_list(doc: Document, expected_n: int) -> list[str]:
    """Extract ordered gene symbols from the exemplar's gene-list appendix table."""
    # Never take the longest table. Drug targets and amino-acid abbreviations
    # can look like gene symbols, and MET and TYR are valid in a gene list.
    candidates = []
    for table in doc.element.body.findall(qn("w:tbl")):
        rows = table.findall(qn("w:tr"))
        if not rows:
            continue
        def cell_text(cell):
            return "".join(n.text or "" for n in cell.iter(qn("w:t"))).strip()

        header = cell_text(rows[0])
        hrd = header == "DNA损伤修复相关基因"
        if not hrd and not re.match(r"^(?:Gene List|(?:[0-9]+)?基因(?:检测)?列表)", header):
            continue
        genes = []
        for row in rows[1:]:
            cells = [cell_text(c) for c in row.findall(qn("w:tc"))]
            if hrd and cells == ["重要信号通路相关基因"]:
                break
            if hrd and len(cells) == 1 and cells[0] in {
                "靶向治疗、预后和耐药相关基因", "遗传易感相关基因", "融合基因"
            }:
                continue
            for symbol in filter(None, cells):
                if symbol in {"HER2", "ERBB2（HER2）", "ERBB2(HER2)"}:
                    symbol = "ERBB2"
                if not RE_GENE_SYMBOL.fullmatch(symbol):
                    raise ValueError("Unrecognized symbol in gene-list appendix")
                if hrd and symbol in genes:
                    continue
                genes.append(symbol)
        if len(genes) != expected_n or len(set(genes)) != expected_n:
            raise ValueError(f"Gene-list appendix mismatch: expected {expected_n}, got {len(set(genes))}")
        candidates.append(genes)
    if len(candidates) != 1:
        raise ValueError(f"Expected one explicit gene-list appendix, got {len(candidates)}")
    return candidates[0]


def is_basic_info_table(tbl) -> bool:
    if not tbl.rows or len(tbl.rows) > 12:
        return False
    joined = "".join(c.text for r in tbl.rows[:4] for c in unique_row_cells(r))
    hits = sum(1 for k in ("姓名", "性别", "年龄", "样本类型", "临床诊断", "样本编号") if k in joined)
    return hits >= 3


def variableize_basic_info_table(tbl) -> int:
    changed = 0
    for row in tbl.rows:
        cells = unique_row_cells(row)
        i = 0
        while i < len(cells):
            lbl = re.sub(r"[\s：:（）()]", "", cells[i].text)
            if lbl in LABEL_TO_FIELD and i + 1 < len(cells):
                next_lbl = re.sub(r"[\s：:（）()]", "", cells[i + 1].text)
                if next_lbl not in LABEL_TO_FIELD:
                    replace_cell_text(cells[i + 1], jfield(LABEL_TO_FIELD[lbl]))
                    changed += 1
                    i += 2
                    continue
            i += 1
    return changed


def rebuild_loop_table(tbl, header_rows: int, loop_expr: str, cell_exprs: list[str], keep_tail_rows: int = 0) -> None:
    """Turn a multi-row result table into a docxtpl {%tr for ...%} loop preserving styling."""
    total = table_row_count(tbl)
    if total <= header_rows:
        return
    data_start = header_rows
    data_end = max(data_start + 1, total - keep_tail_rows)
    # Remove extra data rows, leaving exactly 1 template data row at data_start
    for idx in range(data_end - 1, data_start, -1):
        remove_row_at(tbl, idx)

    # Clone data_start twice: before (for start tag) and after (for endfor tag)
    data_row_xml = clone_row_xml(tbl, data_start)
    start_row_xml = copy.deepcopy(data_row_xml)
    end_row_xml = copy.deepcopy(data_row_xml)

    # Populate template data row at data_start
    cells = unique_row_cells(tbl.rows[data_start])
    for ci, cell in enumerate(cells):
        expr = cell_exprs[ci] if ci < len(cell_exprs) else ""
        replace_cell_text(cell, expr)

    insert_row_xml(tbl, data_start, start_row_xml)
    insert_row_xml(tbl, data_start + 2, end_row_xml)
    set_loop_marker_row(tbl.rows[data_start], "{%tr " + loop_expr + " %}")
    set_loop_marker_row(tbl.rows[data_start + 2], "{%tr endfor %}")


def variableize_table(tbl, spec: PanelSpec, stats: dict[str, int]) -> None:
    if not tbl.rows:
        return
    r0_cells = unique_row_cells(tbl.rows[0])
    r0_list = [re.sub(r"\s+", "", c.text) for c in r0_cells]
    r0_join = "|".join(r0_list)
    r1_list = [re.sub(r"\s+", "", c.text) for c in unique_row_cells(tbl.rows[1])] if len(tbl.rows) > 1 else []
    r1_join = "|".join(r1_list)

    # 1. Basic info table
    if is_basic_info_table(tbl):
        variableize_basic_info_table(tbl)
        stats["basic_info"] += 1
        return

    # 2. Fixed appendix tables — NEVER break gene lists or amino acid tables!
    if any(k in r0_join for k in ("GeneList", "基因检测列表", "基因列表", "DNA损伤修复", "氨基酸缩写", "6基因列表")):
        stats["appendix_kept"] += 1
        return

    # 3. 2.1 / 1.1 Somatic Variant + Targeted Drug table (9 or 10 cols)
    if "基因名称" in r0_join and "基因突变信息" in r0_join and len(tbl.rows) >= 3:
        header_rows = 2 if ("转录本" in r1_join or "外显子" in r1_join) else 1
        ncols_unique = len(unique_row_cells(tbl.rows[header_rows]))
        has_tier = "变异类别" in r1_join or "变异分级" in r1_join or ncols_unique >= 10
        if has_tier:
            exprs = [
                "{{ row.gene }}",
                "{{ row.transcript }}",
                "{{ row.chr }}",
                "{{ row.exon }}",
                "{{ row.locus }}",
                "{{ row.var_type_cn }}",
                "{{ row.clinical_significance or row.tier or '' }}",
                "{{ row.af_pct }}",
                "{{ row.benefit_drugs }}",
                "{{ row.caution_drugs }}",
            ]
        else:
            exprs = [
                "{{ row.gene }}",
                "{{ row.transcript }}",
                "{{ row.chr }}",
                "{{ row.exon }}",
                "{{ row.locus }}",
                "{{ row.var_type_cn }}",
                "{{ row.af_pct }}",
                "{{ row.benefit_drugs }}",
                "{{ row.caution_drugs }}",
            ]
        rebuild_loop_table(tbl, header_rows, "for row in variants_2_1", exprs)
        stats["variants_2_1"] += 1
        return

    # 4. Summary targeted drug tips table (4 cols: 基因 | 突变位点 | 潜在获益 | 可能耐药)
    if "突变位点" in r0_join and "潜在获益" in r0_join:
        rebuild_loop_table(
            tbl,
            1,
            "for row in targeted_drug_tips",
            ["{{ row.gene }}", "{{ row.variant_site }}", "{{ row.benefit_drugs }}", "{{ row.caution_drugs }}"],
        )
        stats["targeted_drug_tips"] += 1
        return

    # 5. TMB / MSI / Immuno biomarker summary table
    if ("生物标志" in r0_join or "MSI检测结果" in r0_join) and "用药提示" in r0_join:
        for row in tbl.rows[1:]:
            cells = unique_row_cells(row)
            if not cells:
                continue
            label = cells[0].text
            if "TMB" in label or "突变负荷" in label:
                if len(cells) >= 3:
                    replace_cell_text(cells[1], jfield("tmb_summary"))
                    replace_cell_text(cells[2], jfield("immuno_tips", "--"))
                elif len(cells) == 2:
                    replace_cell_text(cells[1], jfield("tmb_summary"))
            elif "MSI" in label or "微卫星" in label:
                if len(cells) >= 3:
                    replace_cell_text(cells[1], jfield("msi_summary"))
                    replace_cell_text(cells[2], jfield("msi_tips", "--"))
                elif len(cells) == 2:
                    replace_cell_text(cells[1], jfield("msi_summary"))
            elif "正相关" in label and len(cells) >= 2:
                replace_cell_text(cells[1], jfield("immune_positive_result", "未检出"))
            elif "负相关" in label and len(cells) >= 2:
                replace_cell_text(cells[1], jfield("immune_negative_result", "未检出"))
            elif "超进展" in label and len(cells) >= 2:
                replace_cell_text(cells[1], jfield("immune_hyperprogression_result", "未检出"))
            elif "PD-L1" in label.upper() and len(cells) >= 2:
                replace_cell_text(cells[1], jfield("pdl1_result"))
        stats["biomarker_summary"] += 1
        return

    # 6. Ovarian HRD Summary table (T02: 检测类型 | 检测结果)
    if spec.has_hrd and "检测类型" in r0_join and "检测结果" in r0_join:
        for row in tbl.rows[1:]:
            cells = unique_row_cells(row)
            if len(cells) < 2:
                continue
            sub = "".join(c.text for c in cells[:-1])
            val_cell = cells[-1]
            if "体细胞变异" in sub:
                replace_cell_text(val_cell, jfield("somatic_variant_summary", "详见第二部分变异检测结果"))
            elif "Ⅰ类" in sub or "I类" in sub:
                replace_cell_text(val_cell, jfield("tier1_variants_summary", "未检出"))
            elif "Ⅱ类" in sub or "II类" in sub:
                replace_cell_text(val_cell, jfield("tier2_variants_summary", "未检出"))
            elif "胚系" in sub:
                replace_cell_text(val_cell, jfield("germline_summary", "未检出"))
            elif "HRD状态" in sub:
                replace_cell_text(val_cell, jfield("hrd_status"))
            elif "HRD评分" in sub:
                replace_cell_text(val_cell, jfield("hrd_score"))
            elif "MSI" in sub or "微卫星" in sub:
                replace_cell_text(val_cell, jfield("msi_summary"))
            elif "错配修复" in sub or "MMR" in sub:
                replace_cell_text(val_cell, jfield("mmr_summary", "未检出"))
            elif "BRCA" in sub:
                replace_cell_text(val_cell, jfield("hrd_brca_summary"))
            else:
                replace_cell_text(val_cell, jfield("hrd_other_summary", "未提供"))
        stats["hrd_summary"] += 1
        return

    # 7. Ovarian HRD Detail Result table (T05: 检测项 | 检测结果 | HRD状态 | 用药提示)
    if "HRD状态" in r0_join and "用药提示" in r0_join:
        hrd_row_map = {
            "BRCA1": ("hrd_brca1_variant", "hrd_brca1_origin"),
            "BRCA2": ("hrd_brca2_variant", "hrd_brca2_origin"),
            "TAI": ("hrd_tai_score", "hrd_score"),
            "LST": ("hrd_lst_score", "hrd_score"),
            "LOH": ("hrd_loh_score", "hrd_score"),
        }
        status_written = False
        hint_written = False
        for row in tbl.rows[2:]:
            cells = unique_row_cells(row)
            if not cells:
                continue
            item_lbl = cells[0].text.strip()
            for key, (f1, f2) in hrd_row_map.items():
                if key in item_lbl.upper():
                    if len(cells) >= 2:
                        prefix = f"{key}=" if key in {"TAI", "LST", "LOH"} else ""
                        replace_cell_text(cells[1], prefix + jfield(f1))
                    if len(cells) >= 3:
                        if key in {"TAI", "LST", "LOH"}:
                            replace_cell_text(cells[2], "HRD评分*=" + jfield(f2))
                        else:
                            replace_cell_text(cells[2], jfield(f2, "--"))
                    if len(cells) >= 4 and not status_written:
                        replace_cell_text(cells[3], jfield("hrd_status"))
                        status_written = True
                    if len(cells) >= 5 and not hint_written:
                        replace_cell_text(cells[4], jfield("hrd_drug_hint", "待真实HRD输入联调后确认"))
                        hint_written = True
                    break
        stats["hrd_detail"] += 1
        return

    # 8. PD-L1 IHC table (检测项目 | 检测方法 | TPS | CPS | 结果判定)
    if "TPS" in r0_join and "CPS" in r0_join:
        if len(tbl.rows) >= 2:
            cells = unique_row_cells(tbl.rows[1])
            pdl1_exprs = [
                jfield("pdl1_assay_name", "PD-L1"),
                jfield("pdl1_method", "免疫组化（IHC）"),
                jfield("pdl1_tps"),
                jfield("pdl1_cps"),
                jfield("pdl1_result"),
            ]
            for ci, cell in enumerate(cells):
                if ci < len(pdl1_exprs):
                    replace_cell_text(cell, pdl1_exprs[ci])
            for idx in range(table_row_count(tbl) - 1, 1, -1):
                remove_row_at(tbl, idx)
        stats["pdl1"] += 1
        return

    # 9. Hereditary / Germline tumor table
    if ("基因名称" in r0_join and "基因型" in r0_join) or "胚系" in r0_join:
        header_rows = 2 if ("碱基突变" in r1_join or "转录本" in r1_join) else 1
        if table_row_count(tbl) > header_rows:
            for idx in range(table_row_count(tbl) - 1, header_rows, -1):
                remove_row_at(tbl, idx)
            cells = unique_row_cells(tbl.rows[header_rows])
            for ci, cell in enumerate(cells):
                replace_cell_text(cell, jfield("germline_summary", "未检出") if ci == 0 else "--")
        stats["germline"] += 1
        return

    # 10. Immune positive/negative/hyperprogression gene tables (基因 | 检测结果 | 临床解读)
    if r0_list[:2] == ["基因", "检测结果"] or ("基因" in r0_join and "临床解读" in r0_join):
        body_text = "".join(c.text for r in tbl.rows[1:] for c in unique_row_cells(r))
        if "超进展" in body_text or "MDM2" in body_text or "DNMT3A" in body_text:
            var = "immune_hyperprogression_results"
        elif "耐药" in body_text or "负相关" in body_text or "JAK1" in body_text or "B2M" in body_text:
            var = "immune_negative_results"
        else:
            var = "immune_positive_results"
        rebuild_loop_table(
            tbl,
            1,
            f"for row in {var}",
            ["{{ row.gene }}", "{{ row.result }}", "{{ row.interpretation }}"],
        )
        stats["immune_tables"] += 1
        return

    # 11. MMR table (检测内容 | 检测结果 | 检测意义)
    if r0_list[:3] == ["检测内容", "检测结果", "检测意义"]:
        for row in tbl.rows[1:]:
            cells = unique_row_cells(row)
            if len(cells) >= 2:
                replace_cell_text(cells[1], "未检出（待核对）")
        stats["mmr_table"] += 1
        return

    # 12. NCCN / Guideline gene table
    if r0_list[:3] == ["检测基因", "检测内容", "检测结果"]:
        rebuild_loop_table(
            tbl,
            1,
            "for row in nccn_results",
            ["{{ row.gene }}", "{{ row.content }}", "{{ row.result }}"],
        )
        stats["nccn_table"] += 1
        return
    if "检测基因" in r0_join and "检测结果" in r0_join and len(tbl.rows) >= 2:
        for row in tbl.rows[1:]:
            cells = unique_row_cells(row)
            if len(cells) >= 2:
                replace_cell_text(cells[-1], "未检出（待核对）")
        stats["guideline_table"] += 1
        return

    # 13. HLA-I typing table
    if "分型结果" in r0_join and "杂合性" in r0_join:
        for row in tbl.rows[1:]:
            cells = unique_row_cells(row)
            for ci in range(1, len(cells)):
                replace_cell_text(cells[ci], "未提供（待核对）" if ci == 1 else "--")
        stats["hla_table"] += 1
        return

    # 14. Chemotherapy PGx individual drug detail tables (6 cols: <drug> | 基因 | 检测位点 | 等级 | 检测结果 | 用药提示)
    if "检测位点" in r0_join and "用药提示" in r0_join and len(r0_list) >= 5:
        drug_hdr = r0_list[0].lower()
        matched_var = None
        for prefix, var_name in CHEMO_HEADER_TO_VAR:
            if prefix in drug_hdr:
                matched_var = var_name
                break
        # Check if last row is a "结果解析：" summary footer row
        has_footer = (
            len(tbl.rows) >= 3
            and "结果解析" in unique_row_cells(tbl.rows[-1])[0].text
        )
        keep_tail = 1 if has_footer else 0
        if matched_var:
            rebuild_loop_table(
                tbl,
                1,
                f"for row in {matched_var}",
                [
                    '{{ row.DrugDisplay or "" }}',
                    '{{ row.Gene or "" }}',
                    '{{ row.Locus or "" }}',
                    '{{ row.Level or "" }}',
                    '{{ row.Genotype or "" }}',
                    '{{ row.Result or "" }}',
                ],
                keep_tail_rows=keep_tail,
            )
            stats["chemo_detail_bound"] += 1
        else:
            # Unmapped PGx table: neutralize seed genotypes/rsIDs cleanly
            data_end = table_row_count(tbl) - keep_tail
            for idx in range(data_end - 1, 1, -1):
                remove_row_at(tbl, idx)
            if table_row_count(tbl) > 1 + keep_tail:
                cells = unique_row_cells(tbl.rows[1])
                for ci, cell in enumerate(cells):
                    replace_cell_text(cell, "未提供（待核对）" if ci == 0 else "--")
            stats["chemo_detail_neutralized"] += 1
        return

    # 15. Chemotherapy summary table (化疗药物检测结果 or 化疗药物 | 检测结果 | 剂量安全性评价)
    if "化疗" in r0_join and ("检测结果" in r0_join or "剂量安全性" in r0_join or "镇痛" in r0_join):
        if len(tbl.rows) >= 2:
            if len(unique_row_cells(tbl.rows[1])) == 3 and "剂量安全性" in r0_join:
                for row in tbl.rows[1:]:
                    cells = unique_row_cells(row)
                    if len(cells) >= 3:
                        replace_cell_text(cells[1], jfield("ugt1a1_result", "未提供"))
                        replace_cell_text(cells[2], jfield("ugt1a1_safety", "待核对"))
            else:
                for idx in range(table_row_count(tbl) - 1, 1, -1):
                    remove_row_at(tbl, idx)
                cells = unique_row_cells(tbl.rows[1])
                for ci, cell in enumerate(cells):
                    replace_cell_text(cell, jfield("chemo_summary", "详见第四节化疗药物明细") if ci == 0 else "--")
        stats["chemo_summary"] += 1
        return

    # 16. QC tables (2-col or 4-col)
    if "质控项" in r0_join or "质控项目" in r0_join:
        for row in tbl.rows[1:]:
            cells = unique_row_cells(row)
            if len(cells) < 2:
                continue
            label_blob = compact("".join(c.text for c in cells[:2]))
            val_idx = 2 if len(cells) >= 4 else 1
            matched_qc = None
            for k, fname in QC_METRIC_FIELDS:
                if k in label_blob:
                    matched_qc = fname
                    break
            if matched_qc:
                default_val = "合格" if matched_qc.startswith("qc_") else "未提供"
                replace_cell_text(cells[val_idx], jfield(matched_qc, default_val))
            else:
                replace_cell_text(cells[val_idx], "未提供")
        stats["qc_table"] += 1
        return

    # 17. Fixed approved targeted drug intro tables (药物名称 | 相关基因 | 药物介绍/药物适应情况)
    if r0_list[:2] == ["药物名称", "相关基因"]:
        stats["drug_intro_kept"] += 1
        return


def insert_review_banner(doc: Document) -> None:
    """Insert the visible non-clinical review notice right after the cover title."""
    anchor = None
    for p in doc.paragraphs[:40]:
        if p.text.strip():
            anchor = p
            break
    if anchor is None:
        return
    if REVIEW_NOTICE in "\n".join(p.text for p in doc.paragraphs[:60]):
        return
    new_p = OxmlElement("w:p")
    anchor._element.addnext(new_p)
    para = Paragraph(new_p, anchor._parent)
    run = para.add_run(REVIEW_NOTICE)
    run.font.name = "微软雅黑"
    run.font.size = Pt(9.5)
    run.bold = True
    run.font.color.rgb = RGBColor(0xB9, 0x1C, 0x1C)
    run._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")


def collapse_part3_to_marker(doc: Document) -> bool:
    """Collapse seed patient's Part 3 per-variant/drug prose into __PART3_MARKER__."""
    paras = list(doc.paragraphs)
    # Find LAST occurrence of the Part 3 start heading (skipping TOC entries!)
    start_patterns = (
        r"^第三部分[：:]\s*基因变异",
        r"^[23]\.1\s*基因变异解析$",
        r"^1\.1\s*体细胞基因变异解析$",
        r"^体细胞基因变异解析$",
        r"^(?:[12]\.\s*)?靶向用药提示解析$",
        r"^第二部分[：:]\s*检测结果解析$",
    )
    end_patterns = (
        r"^第[三四]部分[：:]\s*附录",
        r"^第四部分[：:]",
        r"^[34]\.1\s*基因检测列表$",
        r"^3\.1\s*文中参考文献",
        r"^(?:[345]\.\s*)?参考文献[：:]?$",
        r"^基因检测列表$",
    )
    start_idx = None
    for pat in start_patterns:
        matches = [
            i for i, p in enumerate(paras)
            if re.match(pat, re.sub(r"\s+", " ", p.text).strip())
            and not re.search(r"\d+$", p.text.strip())  # skip TOC page-number lines
        ]
        if matches:
            start_idx = matches[-1]
            break
    if start_idx is None:
        return False

    end_idx = None
    for i in range(start_idx + 1, len(paras)):
        t = re.sub(r"\s+", " ", paras[i].text).strip()
        if any(re.match(pat, t) for pat in end_patterns):
            end_idx = i
            break
    if end_idx is None or end_idx <= start_idx + 1:
        return False

    # Keep the heading at start_idx, put __PART3_MARKER__ in start_idx+1, remove rest up to end_idx
    replace_paragraph_text(paras[start_idx + 1], "__PART3_MARKER__")
    for i in range(end_idx - 1, start_idx + 1, -1):
        remove_paragraph(paras[i])
    return True


def scrub_residual_text(text: str, seed_tokens: set[str]) -> str:
    """Scrub seed patient tokens and residual hardcoded variant/date/ID literals.

    Bind recognizable sample IDs / dates / labeled cover lines to Jinja fields
    BEFORE falling back to literal seed-token erasure so cover & header fields
    remain data-driven for every patient.
    """
    if not text or "{{" in text or "{%" in text:
        out = text
        for tok in sorted(seed_tokens, key=len, reverse=True):
            if tok in out:
                out = out.replace(tok, "")
        return out

    out = text
    # Bind labeled cover/header lines first (e.g. "报告编号：xxx", "样本编号：xxx", "报告日期：xxx")
    out = re.sub(
        r"((?:报告编号|报告编码)[：:]\s*)\S+",
        r"\1{{ report_number | default('未提供', true) }}",
        out,
    )
    out = re.sub(
        r"((?:样本编号|样本条形码|项目编码)[：:]\s*)\S+",
        r"\1{{ sample_id | default('未提供', true) }}",
        out,
    )
    out = re.sub(
        r"((?:送检日期|收样日期|样本接收日期)[：:]\s*)\S+",
        r"\1{{ receive_date | default('未提供', true) }}",
        out,
    )
    out = re.sub(
        r"((?:报告日期|报告时间)[：:]\s*)\S+",
        r"\1{{ report_date | default('未提供', true) }}",
        out,
    )
    out = RE_DEBUG_DIGITS.sub("", out)
    out = RE_SAMPLE_ID.sub("{{ sample_id | default('未提供', true) }}", out)
    out = RE_DATE_ISO.sub("{{ report_date | default('未提供', true) }}", out)
    out = RE_DATE_COMPACT.sub("{{ report_date | default('未提供', true) }}", out)
    # Now erase any remaining explicit seed identity tokens (names, hospitals, phones)
    for tok in sorted(seed_tokens, key=len, reverse=True):
        if tok in out:
            out = out.replace(tok, "未提供")
    out = RE_PHONE.sub("未提供", out)
    out = RE_HLA_ALLELE.sub("未提供", out)
    out = RE_RSID.sub("待核对位点", out)
    out = RE_CHGVS.sub("待核对位点", out)
    out = SCAN_RE_CHGVS.sub("待核对位点", out)
    out = RE_PHGVS.sub("待核对氨基酸变更", out)
    out = SCAN_RE_PHGVS.sub("待核对氨基酸变更", out)
    return out


def variableize_summary_paragraphs(doc: Document, spec: PanelSpec) -> int:
    """Replace patient-specific summary prose (MSI/TMB/somatic/germline/sample type) with Jinja."""
    changed = 0
    for p in doc.paragraphs:
        t = p.text.strip()
        if not t or "{{" in t or "{%" in t:
            continue
        # 1. Sample-type intro sentence ("对委托人 组织 的DNA样本...")
        if re.match(r"^对(?:委托人|受检者)\s+\S+\s+的\s*DNA\s*样本", t):
            new_t = re.sub(
                r"^(对(?:委托人|受检者)\s+)\S+(\s+的\s*DNA\s*样本)",
                r"\1{{ sample_type | default('组织', true) }}\2",
                t,
            )
            replace_paragraph_text(p, new_t)
            changed += 1
            continue
        # 2. MSI conclusion sentence ("依据本次检测结果，该肿瘤样本为 微卫星稳定（MSS）型...")
        if "依据本次检测结果" in t and ("微卫星" in t or "MSS" in t or "MSI" in t):
            replace_paragraph_text(
                p,
                "{{ msi_detail_sentence | default('依据本次检测结果，该肿瘤样本微卫星状态：' ~ (msi_summary | default('未提供', true)) ~ '。', true) }}",
            )
            changed += 1
            continue
        # 3. TMB numeric result sentence ("本次检测...TMB值为XX muts/Mb...")
        if ("本次检测" in t or "该样本" in t) and "TMB" in t and re.search(r"(?:muts?/Mb|突变负荷为|TMB[值为=：:]\s*\d)", t, re.I):
            replace_paragraph_text(
                p,
                "{{ tmb_detail_sentence | default('本次检测肿瘤突变负荷（TMB）：' ~ (tmb_summary | default('未提供', true)) ~ '。', true) }}",
            )
            changed += 1
            continue
        # 4. Somatic variant summary prose ("对委托人样本中...检出体细胞变异：X个...")
        if ("检出体细胞变异" in t or "与靶向药物相关的变异" in t) and ("对委托人" in t or "本次检测" in t or "该样本" in t):
            replace_paragraph_text(
                p,
                f"对委托人样本中与本检测项目相关的{spec.gene_count}个基因进行高通量测序。"
                "检出与靶向药物相关的临床变异共 {{ drug_related_count | default('0', true) }} 个，详见后续基因变异检测结果表。",
            )
            changed += 1
            continue
        # 5. Germline conclusion sentence ("在本次检测范围内，未在您的样本中检出遗传性肿瘤...")
        if "在本次检测范围内" in t and "遗传性肿瘤" in t:
            replace_paragraph_text(
                p,
                "{{ germline_conclusion | default('遗传性肿瘤胚系变异结果详见上表，待报告组复核确认。', true) }}",
            )
            changed += 1
            continue
        # 6. Any other short case-result paragraph containing bare amino-acid changes (e.g. MLH1 I115N, MSH2 A230Lfs*16)
        if len(t) < 350 and ("检出" in t or "样本" in t) and RE_BARE_AA_CHANGE.search(t):
            replace_paragraph_text(p, RE_BARE_AA_CHANGE.sub("待核对位点", t))
            changed += 1
            continue
    return changed


def scrub_static_pdl1_images(doc: Document) -> int:
    """Remove any static patient PD-L1 microscopy drawings inside the PD-L1 section."""
    paras = list(doc.paragraphs)
    start_idx = None
    for idx, p in enumerate(paras):
        t = re.sub(r"\s+", "", p.text)
        if len(t) <= 30 and "PD-L1" in t.upper() and ("检测结果" in t or "表达" in t) and not re.search(r"\d+$", t):
            start_idx = idx
    if start_idx is None:
        return 0

    end_idx = len(paras)
    for idx in range(start_idx + 1, min(len(paras), start_idx + 50)):
        t = re.sub(r"\s+", "", paras[idx].text)
        if len(t) <= 35 and re.match(r"^(?:3\.[345]|4\.|第[二三四]部分|微卫星|免疫疗效|化疗)", t):
            end_idx = idx
            break

    children = list(doc.element.body.iterchildren())
    try:
        body_start = children.index(paras[start_idx]._p)
        body_end = children.index(paras[end_idx]._p) if end_idx < len(paras) else len(children)
    except ValueError:
        return 0

    removed = 0
    for child in list(children[body_start + 1 : body_end]):
        if child.tag != qn("w:p"):
            continue
        has_img = bool(list(child.iter(qn("w:drawing"))) or list(child.iter(qn("w:pict"))))
        txt = "".join(n.text or "" for n in child.iter(qn("w:t"))).strip()
        if has_img:
            parent = child.getparent()
            if parent is not None:
                parent.remove(child)
                removed += 1
        elif compact(txt) in {"附图", "附图：", "图1pd-l1表达检测结果"} or ("PD-L1" in txt and txt.startswith("图")):
            para = next((p for p in doc.paragraphs if p._p is child), None)
            if para is not None:
                replace_paragraph_text(
                    para,
                    "未提供病例专属PD-L1免疫组化显微图片（待逐病例上传），本评审草稿已移除历史模板图片。",
                )
    return removed


def scrub_entire_document(doc: Document, seed_tokens: set[str]) -> None:
    """Sweep paragraphs, tables, headers, and footers for any leftover literals."""
    for p in doc.paragraphs:
        if not p.text:
            continue
        cleaned = scrub_residual_text(p.text, seed_tokens)
        if cleaned != p.text:
            replace_paragraph_text(p, cleaned)

    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in unique_row_cells(row):
                for p in cell.paragraphs:
                    if not p.text:
                        continue
                    cleaned = scrub_residual_text(p.text, seed_tokens)
                    if cleaned != p.text:
                        replace_paragraph_text(p, cleaned)

    for sec in doc.sections:
        for container in (sec.header, sec.footer, sec.first_page_header, sec.first_page_footer):
            if container is None:
                continue
            for p in container.paragraphs:
                if p.text:
                    cleaned = scrub_residual_text(p.text, seed_tokens)
                    if cleaned != p.text:
                        replace_paragraph_text(p, cleaned)
            for tbl in container.tables:
                for row in tbl.rows:
                    for cell in unique_row_cells(row):
                        for p in cell.paragraphs:
                            if p.text:
                                cleaned = scrub_residual_text(p.text, seed_tokens)
                                if cleaned != p.text:
                                    replace_paragraph_text(p, cleaned)


def strip_local_image_descriptions(xml: bytes) -> bytes:
    """Remove path-bearing Office picture alt text; leave ordinary accessibility text intact."""
    if not re.search(rb"/Users/|/Volumes/|/home/|/media/|file:/|[A-Za-z]:\\", xml):
        return xml
    tree = etree.fromstring(xml)
    changed = False
    for node in tree.xpath("//*[local-name()='docPr' or local-name()='cNvPr']"):
        for key in ("descr", "title", "name"):
            value = node.get(key, "")
            if re.search(r"/Users/|/Volumes/|/home/|/media/|file:/|[A-Za-z]:\\", value):
                node.set(key, "报告插图")
                changed = True
    return etree.tostring(tree, encoding="UTF-8", xml_declaration=True, standalone=True) if changed else xml


def strip_core_properties_and_custom_xml(docx_path: Path, seed_tokens: set[str]) -> None:
    """Clean docProps/core.xml PII metadata and ensure zero seed tokens across ALL zip XMLs."""
    tmp = docx_path.with_suffix(".clean.docx")
    with ZipFile(docx_path, "r") as zin, ZipFile(tmp, "w", compression=ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            raw = zin.read(item.filename)
            if item.filename == "docProps/core.xml":
                raw = (
                    b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    b'<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
                    b'xmlns:dc="http://purl.org/dc/elements/1.1/" '
                    b'xmlns:dcterms="http://purl.org/dc/terms/" '
                    b'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
                    b"<dc:title>ReportGen Draft Template</dc:title>"
                    b"<dc:creator>ReportGen</dc:creator>"
                    b"<cp:lastModifiedBy>ReportGen</cp:lastModifiedBy>"
                    b"</cp:coreProperties>"
                )
            elif item.filename.endswith((".xml", ".rels")):
                if item.filename.startswith("word/") and item.filename.endswith(".xml"):
                    raw = strip_local_image_descriptions(raw)
                txt = raw.decode("utf-8", "ignore")
                for tok in sorted(seed_tokens, key=len, reverse=True):
                    if tok in txt:
                        txt = txt.replace(tok, "")
                raw = txt.encode("utf-8")
            zout.writestr(item, raw)
    tmp.replace(docx_path)
    _normalize_zip_metadata(docx_path)


def write_panel_rules(panel_dir: Path, spec: PanelSpec, genes: list[str]) -> dict[str, str]:
    """Create panel-scoped rules with matching panel_id and cancer-safe drug boundaries."""
    rules_dir = panel_dir / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    if spec.cancer_scope == "lung":
        src_rules = ROOT / "panels/lung_13/rules"
    else:
        src_rules = ROOT / "panels/crc_358_msi/rules"

    for fname in ("biomarkers.yaml", "drugs.yaml", "guideline_tables.yaml", "report_text.yaml", "style.yaml"):
        src = src_rules / fname
        if not src.exists():
            continue
        payload = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
        if isinstance(payload, dict):
            payload["panel_id"] = spec.panel_id
            payload["status"] = "draft"
            # Prevent CRC-specific targeted/guideline rules from leaking into non-CRC panels
            if spec.cancer_scope in {"ovarian", "gastric", "pan_solid"} and fname == "drugs.yaml":
                payload["description"] = (
                    f"{spec.display_name} 评审草稿药物规则：未完成该癌种医学二审前不继承 CRC 专属药物规则。"
                )
                for list_key in ("rules", "drug_rules", "wildtype_rules", "targeted_rules"):
                    if isinstance(payload.get(list_key), list):
                        payload[list_key] = []
                if isinstance(payload.get("targeted_drugs"), dict):
                    payload["targeted_drugs"] = {}
            if spec.cancer_scope in {"ovarian", "gastric", "pan_solid"} and fname == "guideline_tables.yaml":
                payload["description"] = f"{spec.display_name} 指南基因表草案（待报告组复核）。"
                if isinstance(payload.get("nccn_genes"), list):
                    payload["nccn_genes"] = []
        (rules_dir / fname).write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    display_genes = [{"name": g, "transcript": "", "chromosome": ""} for g in genes[:40]]
    panel_rules = {
        "schema_version": "1.0",
        "panel_id": spec.panel_id,
        "rule_id": "panel",
        "version": "0.1.0",
        "updated": "2026-11-30",
        "status": "draft",
        "description": f"{spec.display_name} draft variant membership and display contract.",
        "variant_filter": {
            "columns": ["ExistIn552"],
            "allowed_values": ["Ⅰ类", "Ⅱ类", "Ⅲ类"],
        },
        "class_i_genes": [],
        "class_ii_genes": [],
        "important_genes": genes[:20],
        "panel_display_genes": display_genes,
    }
    (rules_dir / "panel.yaml").write_text(
        yaml.safe_dump(panel_rules, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return {
        "panel_rules": "rules/panel.yaml",
        "report_text": "rules/report_text.yaml",
        "biomarkers": "rules/biomarkers.yaml",
        "guideline_tables": "rules/guideline_tables.yaml",
        "drugs": "rules/drugs.yaml",
        "style": "rules/style.yaml",
        "filtering": "config/filtering.yaml",
        "drug_brands": "config/drug_brands.yaml",
    }


def write_qa_yaml(panel_dir: Path, spec: PanelSpec) -> None:
    qa = {
        "schema_version": "1.0",
        "panel_id": spec.panel_id,
        "required_text": [REVIEW_NOTICE],
        "forbidden_text": ["未替换", "TODO", "FIXME", "333333"],
        "visual_render": {"enabled": True, "dpi": 120},
    }
    (panel_dir / "qa.yaml").write_text(
        yaml.safe_dump(qa, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


# Only explicit laboratory/clinical sources may populate these values. Never
# convert a missing status to a pass or a missing assay to a negative result.
REVIEW_SOURCES = {
    "qc_extraction_status": ["核酸提取质控结论"],
    "qc_library_status": ["文库构建质控结论"],
    "qc_sequencing_status": ["测序质控结论"],
    "qc_analysis_status": ["分析质控结论"],
    "ugt1a1_result": ["UGT1A1检测结果"],
    "ugt1a1_safety": ["UGT1A1安全性评价"],
    "chemo_summary": ["化疗药物检测小结"],
    "germline_summary": ["胚系变异汇总"],
    "germline_conclusion": ["胚系变异结论"],
    "mmr_summary": ["MMR检测结果"],
    "q30": ["Q30"],
    "avg_depth": ["平均深度", "平均测序深度"],
    "insert_size": ["插入片段", "插入片段长度"],
    "dna_amount": ["DNA总量"],
    "library_diversity": ["文库多样性"],
    "mapping_rate": ["比对率"],
    "tumor_content": ["肿瘤含量", "肿瘤细胞含量"],
    "somatic_variant_summary": ["体细胞变异汇总"],
    "tier1_variants_summary": ["I类变异汇总", "Ⅰ类变异汇总"],
    "tier2_variants_summary": ["II类变异汇总", "Ⅱ类变异汇总"],
    "analgesic_summary": ["癌症镇痛药物小结"],
}


def _bind_front_matter(doc: Document) -> None:
    """Bind cover, text-box salutation and actual header parts, including alternate headers."""
    for part in doc.part.package.parts:
        if str(part.partname).startswith("/word/header"):
            for t in part.element.iter(qn("w:t")):
                if t.text:
                    t.text = re.sub(r"(姓\s*名[：:]\s*)未提供", r"\1{{ patient_name }}", t.text)
    for p in doc.element.body.iter(qn("w:p")):
        # Text boxes can themselves contain paragraphs. Never flatten the drawing's parent.
        runs = [n for n in p.iter(qn("w:t")) if next(n.iterancestors(qn("w:p"))) is p]
        before = "".join(n.text or "" for n in runs)
        after = re.sub(r"尊敬的\s*(?:未提供\s*)?(?:先生|女士)?[：:]", "尊敬的 {{ patient_name }}：", before)
        after = re.sub(r"感谢您选择本机构为您精心定制的[^。]{0,86}检测项目",
                       "您本次选择的检测项目为 {{ project_name }}", after)
        if after != before:
            runs[0].text = after
            for n in runs[1:]:
                n.text = ""


def _clean_draft_breaks(doc: Document) -> None:
    """Move free-standing page breaks to the next heading and drop empty spacer runs."""
    body = doc.element.body
    def empty(p):
        return (p is not None and p.tag == qn("w:p") and
                not any((t.text or "").strip() for t in p.iter(qn("w:t"))) and
                not any(p.find(".//" + qn("w:" + tag)) is not None for tag in
                        ("sectPr", "drawing", "pict", "object", "fldChar", "instrText", "hyperlink")))

    for item in list(body):
        if item.getparent() is not body or not empty(item):
            continue
        if not any(b.get(qn("w:type")) == "page" for b in item.iter(qn("w:br"))):
            continue
        spacers = [item]
        following = item.getnext()
        while empty(following):
            spacers.append(following)
            following = following.getnext()
        # Word often puts a bookmark end between a manual break and the
        # appendix heading. Keep the bookmark, move only the break.
        target = following
        while target is not None and target.tag == qn("w:bookmarkEnd"):
            target = target.getnext()
        if (target is not None and target.tag == qn("w:p")
                and "诊疗知识" in "".join(t.text or "" for t in target.iter(qn("w:t")))):
            following = target
            prev = item.getprevious()
            while empty(prev) and all(n.tag == qn("w:pPr") for n in prev):
                spacers.insert(0, prev)
                prev = prev.getprevious()
        if (following is None or following.tag != qn("w:p")
                or any(True for _ in following.iter(qn("w:sectPr")))):
            continue
        # A page break in a separate line overflows when the previous table
        # just fills a page. Anchor bookmarks to the heading rather than deleting them.
        Paragraph(following, doc).paragraph_format.page_break_before = True
        index = 1
        for spacer in spacers:
            for node in list(spacer):
                if node.tag in (qn("w:bookmarkStart"), qn("w:bookmarkEnd")):
                    following.insert(index, node)
                    index += 1
            body.remove(spacer)


def _neutralize_pan_solid_material(doc: Document) -> None:
    """Remove disease-specific guidance copied from a single source specimen."""
    body = doc.element.body

    def title(node):
        return "".join((t.text or "") for t in node.iter(qn("w:t"))).replace(" ", "").strip()

    def replace_block(start, stop, notice, *, appendix=False):
        nodes = list(body)
        first = next((i for i, p in enumerate(nodes) if p.tag == qn("w:p")
                      and re.match(start, title(p))), None)
        if first is None:
            return
        last = next((i for i in range(first + 1, len(nodes))
                     if nodes[i].tag == qn("w:p") and re.match(stop, title(nodes[i]))), None)
        if last is None:
            raise ValueError("Cannot locate the end of a disease-specific block")
        # A generic date scrub in older masters also matched publication dates.
        # Never drop a case binding, result loop, section boundary or TOC anchor.
        block = nodes[first:last]
        text = "".join(title(node) for node in block)
        variables = set(re.findall(r"{{\s*(\w+)", text))
        if variables - {"report_date"} or "{%" in text or "__PART3_MARKER__" in text:
            raise ValueError("Unexpected result fields in a disease-specific block")
        if any((n.get(qn("w:name")) or "").startswith("_ReportGenToc_")
               for item in block for n in item.iter(qn("w:bookmarkStart"))):
            raise ValueError("A review TOC target overlaps disease-specific content")
        # The old guideline sometimes starts on a new page via a manual
        # break in the preceding footnote. Keep the one-line note with it.
        if first and "检出详情" in title(nodes[first - 1]):
            for br in list(nodes[first - 1].iter(qn("w:br"))):
                if br.get(qn("w:type")) == "page":
                    br.getparent().remove(br)
        first_p = Paragraph(block[0], doc)
        replace_paragraph_text(first_p, notice)
        if (first and "检出详情" in title(nodes[first - 1])
                and "免疫治疗疗效评估" in title(nodes[last])
                and first_p.paragraph_format.page_break_before):
            # The next chapter already starts a new page or section. The
            # one-line review notice belongs with the preceding footnote.
            first_p.paragraph_format.page_break_before = False
        for item in block[1:]:
            for section in list(item.iter(qn("w:sectPr"))):
                props = block[0].get_or_add_pPr()
                if props.find(qn("w:sectPr")) is not None:
                    raise ValueError("Multiple sections inside disease-specific content")
                props.append(section)
            body.remove(item)
        if appendix:
            # The review note fits directly above the general pathways section.
            Paragraph(nodes[last], doc).paragraph_format.page_break_before = False

    for p in doc.paragraphs:
        if re.fullmatch(r".{1,12}癌相关重要基因变异及药物提示", title(p._p)):
            replace_paragraph_text(p, "重要基因变异及药物提示（待复核）")
    replace_block(
        r"^.{1,20}NCCN指南（", r"^(?:3\.)?免疫治疗疗效评估|^靶向用药提示解析",
        "癌种专属指南及推荐方案未核对，暂不列出。")
    replace_block(
        r"^4\.1(?:胰腺癌|肝癌TACE)", r"^4\.[23]临床常用化疗药物评估",
        "4.1 癌种专属化疗方案尚未核实，暂不列出。")
    for p in doc.paragraphs:
        if title(p._p).startswith("4.3临床常用化疗药物评估"):
            replace_paragraph_text(p, p.text.replace("4.3", "4.2", 1))
    replace_block(
        r"^(?:[12]\.)?.{1,14}诊疗知识$", r"^[23]\.癌症相关信号通路",
        "癌种专属诊疗资料尚未核对，暂不列出。", appendix=True)
    # Historical bookmarks are sometimes attached to the edges of deleted text.
    starts = {e.get(qn("w:id")) for e in body.iter(qn("w:bookmarkStart"))}
    ends = {e.get(qn("w:id")) for e in body.iter(qn("w:bookmarkEnd"))}
    for tag in ("bookmarkStart", "bookmarkEnd"):
        for e in list(body.iter(qn("w:" + tag))):
            if e.get(qn("w:id")) in starts ^ ends:
                e.getparent().remove(e)


def _clear_static_calls(doc: Document) -> None:
    body = doc.element.body
    for table in list(body.findall(qn("w:tbl"))):
        label = "".join(n.text or "" for n in table.iter(qn("w:t")))
        # A second table was a continuation of the historical variant table.
        # Its content is now fully generated by the preceding variant loop.
        if "未见突变" in label and "{{" not in label and "转录本" not in label:
            prev = table.getprevious()
            if prev is not None and any(b.get(qn("w:type")) == "page" for b in prev.iter(qn("w:br"))):
                body.remove(prev)
            body.remove(table)
            continue
        if "未检出POLE基因热点突变" in label:
            cells = table.findall(qn("w:tr"))[1].findall(qn("w:tc"))
            for cell in cells[1:]:
                nodes = list(cell.iter(qn("w:t")))
                if nodes:
                    nodes[0].text = "未提供（待核对）"
                    for n in nodes[1:]:
                        n.text = ""
        for n in table.iter(qn("w:t")):
            if n.text:
                n.text = n.text.replace("未检出（待核对）", "未提供（待核对）")


def clear_review_case_artwork(doc: Document, spec: PanelSpec) -> None:
    """Drop historical approvals and per-case result images before packaging a draft."""
    body = list(doc.element.body)

    def text(node) -> str:
        return re.sub(r"\s+", "", "".join(t.text or "" for t in node.iter(qn("w:t"))))

    def remove_images(node) -> None:
        # Removing the complete drawing also drops the uncropped source image
        # in a:imgLayer. Word can otherwise recover it from the package.
        for tag in ("w:drawing", "w:pict", "w:object"):
            for image in list(node.iter(qn(tag))):
                image.getparent().remove(image)

    signoffs = [
        i for i, node in enumerate(body) if node.tag == qn("w:p")
        and "审核者" in text(node) and "报告日期" in text(node)
    ]
    if len(signoffs) != 1:
        raise ValueError(f"{spec.panel_id}: expected one review signature block")
    pos = signoffs[0]
    # In these source families the signatures float over the sign-off row.
    # Their anchors share the preceding paragraph with legal text.
    for node in body[max(0, pos - 1):pos + 1]:
        if node.tag == qn("w:p"):
            remove_images(node)
    replace_paragraph_text(
        Paragraph(body[pos], doc),
        "检测与复核签字　待复核　　　　报告日期：{{ report_date | default('未提供', true) }}",
    )
    if spec.has_hrd:
        attachments = [
            node for node in body
            if node.tag == qn("w:p") and text(node).rstrip("：:") == "附图"
        ]
        if len(attachments) != 1:
            raise ValueError("Expected one HRD case attachment")
        remove_images(attachments[0])
        replace_paragraph_text(Paragraph(attachments[0], doc), "本稿未附本例 HRD 检测图。")
    _prune_unreferenced_images(doc)
    # Word stores original editing layers as HD Photo relationships, which
    # are distinct from ordinary image relationships.
    used = {value for node in doc.element.iter() for value in node.attrib.values()}
    for rid, rel in list(doc.part.rels.items()):
        if rel.reltype.endswith("/hdphoto") and rid not in used:
            doc.part.drop_rel(rid)


def bind_review_results(doc: Document, spec: PanelSpec) -> None:
    """Repair split-run totals, omitted IDs, zero values and legacy case copy."""
    body = doc.element.body

    def content(el):
        return "".join(n.text or "" for n in el.iter(qn("w:t")))

    # Some source reports were ordered with an extra assay outside this SKU.
    # Do not carry that case's images, comments or associated drug table forward.
    if not spec.has_pdl1:
        children = list(body)
        for i, node in enumerate(children):
            if "pdl1_tps" not in content(node):
                continue
            start = i - 1
            end = next((j for j in range(i + 1, len(children))
                        if re.match(r"^3[.]2\s*免疫疗效", content(children[j]).strip())), None)
            if start < 0 or "PD-L1" not in content(children[start]) or not end:
                raise ValueError(f"{spec.panel_id}: unrecognized extra PD-L1 section")
            for stale in children[start + 1:end]:
                body.remove(stale)
            replace_paragraph_text(Paragraph(children[start], doc), "3.1 检测范围说明")
            notice = Paragraph(children[start], doc).insert_paragraph_before("本项目不包含 PD-L1 免疫组化结果。")
            children[start].addnext(notice._p)
            _prune_unreferenced_images(doc)

    from scripts.review_template_toc import install_review_toc
    install_review_toc(doc)
    _bind_front_matter(doc)
    # Retain the printed cover and remove a duplicate logo plus stray editor text.
    if spec.panel_id == "solid_66_pdl1":
        first = body[0]
        if len(list(first.iter(qn("w:drawing")))) != 2:
            raise ValueError("Unexpected 66-gene cover artwork")
        for node in list(first.iter(qn("w:t"))):
            node.text = ""
        for node in list(first.iter(qn("w:br"))):
            node.getparent().remove(node)
        extra = list(first.iter(qn("w:drawing")))[1]
        extra.getparent().remove(extra)
    _clear_static_calls(doc)
    _clean_draft_breaks(doc)
    if spec.cancer_scope == "pan_solid":
        _neutralize_pan_solid_material(doc)
    _prune_unreferenced_images(doc)
    if spec.cancer_scope == "lung":
        info = next(x for x in body if x.tag == qn("w:tbl") and "patient_name" in content(x))
        anchor = OxmlElement("w:p")
        info.addnext(anchor)
        Paragraph(anchor, doc).add_run("{% if cnv_review_required %}{{ immune_hyperprogression_result }}{% endif %}")
    needs_id = not re.search(r"{{\s*sample_id\b", content(body))
    for node in body.iter(qn("w:p")):
        texts = list(node.iter(qn("w:t")))
        if not texts:
            continue
        text = "".join(t.text or "" for t in texts)
        if re.search(r"{{\s*report_date\b", text) and not re.search(r"报告(?:日期|时间)", text):
            # Historical database, citation and approval dates must never be
            # drawn from a specimen's report date.
            if "annovar" in text.lower():
                texts[0].text = "分析软件、参考基因组及数据库版本未提供，待核对原始分析记录。"
            elif "FDA" in text:
                texts[0].text = "历史药品批准信息待核对。"
            else:
                texts[0].text = "该条历史参考资料的日期或标识待核对。"
            for t in texts[1:]:
                t.text = ""
            continue
        if re.fullmatch(r"姓\s*名[：:]\s*未提供\s*", text):
            texts[0].text = text.replace("未提供", "{{ patient_name | default('未提供', true) }}")
            for t in texts[1:]:
                t.text = ""
        if needs_id and REVIEW_NOTICE in text:
            texts[-1].text += "  样本编号 {{ sample_id }}"
            needs_id = False
        if re.fullmatch(r"[*＊]?本次共检出体细胞变异[：:]\d+个，其中与靶向药物(?:用药)?相关的变异有[：:]\d+个。?", re.sub(r"\s+", "", text)):
            texts[0].text = ("*本次共检出体细胞变异：{{ total_variants_count }}个，"
                             "其中与靶向药物用药相关的变异有：{{ drug_related_count }}个。")
            for t in texts[1:]:
                t.text = ""
        if compact(text).startswith("癌症镇痛药物小结依据该样本"):
            texts[0].text = "癌症镇痛药物小结：{{ analgesic_summary }}"
            for t in texts[1:]:
                t.text = ""
    if needs_id:
        raise ValueError("Review notice unavailable for sample identification")
    for tag in body.iter(qn("w:t")):
        value = tag.text or ""
        if value.strip() in {"女士", "先生", "女士：", "先生："}:
            tag.text = value.replace("女士", "").replace("先生", "")
        if "{{" not in value:
            continue
        value = value.replace("row.clinical_significance or row.tier or ''", "row.gene_class")
        value = re.sub(r"default\('(?:合格|未检出|组织|待真实HRD输入联调后确认)', true\)",
                       "default('未提供', true)", value)
        # Numeric zero is a supplied result. Only undefined values use the fallback.
        value = re.sub(r"({{\s*(?:hrd_|pdl1_|q30|avg_depth|insert_size|tumor_content|dna_amount|library_diversity|mapping_rate)[^{}]*?\|\s*default\('[^']*'), true\)", r"\1)", value)
        tag.text = value


def bind_review_contract(manifest: dict, docx_path: Path) -> None:
    manifest["naming"] = {"output_pattern": "{patient_name}_{sample_id}_{project_name}_{report_date}_评审草稿.docx"}
    if manifest["display_name"] not in manifest["aliases"]:
        manifest["aliases"].append(manifest["display_name"])
    contract = manifest["input_contract"]
    with ZipFile(docx_path) as archive:
        xml = archive.read("word/document.xml").decode()
    for key, aliases in REVIEW_SOURCES.items():
        if re.search(r"{{\s*" + key + r"\b", xml):
            contract["optional_source_fields"][key] = aliases
    contract["missing_source_defaults"] = {"sample_type": "未提供"}
    # Short templates put case interpretations between their own headings.
    # Without these bounds QA falls back to searching fixed appendices as well.
    scan = (manifest.get("part3_knowledge") or {}).get("cross_cancer_residual_scan")
    if scan and scan.get("scan_scope") == "part3":
        titles = [p.text.strip() for p in Document(docx_path).paragraphs]
        marker = "__PART3_MARKER__"
        if titles.count(marker) != 1:
            raise ValueError("Expected one dynamic interpretation section")
        i = titles.index(marker)
        if not 0 < i < len(titles) - 1:
            raise ValueError("Dynamic interpretations need section boundaries")
        start, end = titles[i - 1], titles[i + 1]
        if not start.startswith("第三部分："):
            if (not start or titles.count(start) != 1
                    or not re.fullmatch(r"(?:[345]\.\s*)?参考文献", end)):
                raise ValueError("Ambiguous interpretation boundaries in short template")
            scan.update(start_heading=start, end_heading=end)


def build_panel_yaml(
    spec: PanelSpec,
    template_id: str,
    exemplar_sha256: str,
    rules_map: dict[str, str],
    genes: list[str],
) -> dict[str, Any]:
    required_tables = ["Variations"]
    optional_tables = ["QC", "TMB", "Msisensor", "Hereditary_tumor", "CtDrug", "Hotspot", "Cnv", "Fusion", "HLA", "Ct1000", "Ct15"]
    if spec.has_hrd:
        optional_tables.append("HRD")

    optional_source_fields: dict[str, list[str]] = {
        "patient_name": ["患者姓名", "姓名"],
        "sample_id": ["样本编号", "样本条形码"],
        "report_number": ["报告编号", "报告编码"],
        "clinical_diagnosis": ["临床诊断", "肿瘤类型"],
    }
    if spec.has_pdl1:
        optional_source_fields.update({
            "pdl1_tps": ["PD-L1 TPS", "TPS", "PD-L1 TPS（%）"],
            "pdl1_cps": ["PD-L1 CPS", "CPS"],
            "pdl1_result": ["PD-L1结果", "PD-L1 Result"],
            "pdl1_assay_name": ["PD-L1检测名称"],
            "pdl1_method": ["PD-L1检测方法"],
        })
    if spec.has_hrd:
        optional_source_fields.update(
            {
                "hrd_score": ["HRD评分", "HRD_Score", "GIS"],
                "hrd_tai_score": ["TAI评分", "TAI"],
                "hrd_lst_score": ["LST评分", "LST"],
                "hrd_loh_score": ["LOH评分", "LOH"],
                "hrd_status": ["HRD状态", "HRD_Status"],
                "hrd_brca1_variant": ["BRCA1变异", "BRCA1"],
                "hrd_brca2_variant": ["BRCA2变异", "BRCA2"],
                "hrd_brca1_origin": ["BRCA1变异来源", "BRCA1_Origin"],
                "hrd_brca2_origin": ["BRCA2变异来源", "BRCA2_Origin"],
                "hrd_brca_summary": ["BRCA变异汇总", "BRCA_Summary"],
                "hrd_other_summary": ["其他变异汇总", "Other_Summary"],
                "hrd_drug_hint": ["HRD用药提示", "HRD_Drug_Hint"],
            }
        )

    case_fields = [k for k in optional_source_fields if k.startswith(("hrd_", "pdl1_"))]
    required = ["Gene_Symbol", "ExistIn552", "cHGVS"]
    if genes and not spec.has_hrd:
        required.append(f"ExistInsmall{spec.gene_count}")
    part3_cfg: dict[str, Any] = {
        "enabled": True,
        "release_mode": "report_group_pilot_draft",
    }
    terms = spec.cross_cancer_terms
    if spec.cancer_scope == "pan_solid":
        # A multi-cancer template does not establish that the seed cohort
        # applies to this specimen. Keep the measured data, not that narrative.
        terms = ("结直肠癌", "结肠癌", "直肠癌", "大肠癌", "胃癌", "肺癌", "肺腺癌",
                 "胰腺癌", "卵巢癌", "乳腺癌", "子宫内膜癌", "胆管癌", "肝癌")
    if terms:
        part3_cfg["cross_cancer_residual_scan"] = {
            "enabled": True,
            "severity": "warn",
            "scan_scope": "part3",
            "runtime_action": "suppress_unsafe_fields",
            "suppressed_text": "此处历史研究的适用范围尚未核实，相关解读待复核。",
            "terms": list(terms),
            "notice": f"第三部分检测到跨癌种历史术语；{spec.display_name}当前仅为报告组评审草稿，正式放行前需完成专属医学复核。",
        }

    doc: dict[str, Any] = {
        "schema_version": "1.0",
        "panel_id": spec.panel_id,
        "display_name": spec.display_name,
        "version": "0.1.0",
        "status": "draft",
        "description": f"{REVIEW_NOTICE}（模板族：{spec.family}；目标基因规模：n={spec.gene_count}）",
        "aliases": list(spec.aliases) or [spec.panel_id, spec.display_name],
        "project_detector_rules": {
            "priority": spec.priority,
            "keywords": list(spec.keywords) or [spec.display_name],
            "keyword_groups": [
                {
                    "any": [{"type": "regex", "pattern": spec.regex_pattern}],
                    "weight": 1,
                }
            ]
            if spec.regex_pattern
            else [],
        },
        "release_governance": {"review_only": True},
        "batch_generation": {
            "enabled": not spec.has_pdl1 and not spec.has_hrd,
            "clinical_info_mode": "case_isolated_optional",
            "missing_display_defaults": {"patient_name": "未提供"},
            "shared_field_exclusions": [
                "pdl1_tps",
                "pdl1_cps",
                "pdl1_result",
                "pdl1_image_path",
                *[k for k in case_fields if k not in {"pdl1_tps", "pdl1_cps", "pdl1_result"}],
            ],
            "reason": "PD-L1、HRD 结果须按病例核对，当前该产品仅开放单份评审稿。" if case_fields else "按病例独立生成评审稿。",
        },
        "part3_knowledge": part3_cfg,
        "golden_template_source": {
            "sha256": exemplar_sha256,
            "family": spec.family,
            "builder": "scripts/build_expansion_draft_packages.py",
        },
        "enhancer": "reportgen.core.enhancer_registry:CRC358Enhancer",
        "default_template": template_id,
        "templates": [
            {
                "id": template_id,
                "file": f"templates/{template_id}.docx",
                "version": "0.1.0",
                "status": "draft",
                "description": f"{spec.display_name} 历史终版蒸馏草稿模板（非临床交付）",
                "processors": [
                    "part3_formatted_sections",
                    "rebuild_references",
                    "signature_placeholder",
                    "immune_table_notes",
                    "bullet_lists",
                    "blank_page_cleanup",
                    "toc_refresh",
                    "final_refresh_cleanup",
                    "underlines_and_styles",
                ],
            }
        ],
        "mappings": {"default": "config/mapping.yaml"},
        "rules": rules_map,
        "input_contract": {
            "required_tables": required_tables,
            "optional_tables": optional_tables,
            "required_single_fields": ["patient_name", "sample_id", "project_name", "report_date"],
            "optional_source_fields": optional_source_fields,
            "required_columns": {"Variations": required},
            "case_result_fields": case_fields,
        },
        "template_contract": {
            "required_variables": ["patient_name", "sample_id", "clinical_diagnosis"],
            "required_lists": ["variants_2_1"],
        },
        "golden_cases": [
            {
                "id": f"{spec.panel_id}_draft_smoke",
                "runner": "backend.tests.test_expansion_panels:test_expansion_excel_to_word",
                "command": f"python -m pytest 'backend/tests/test_expansion_panels.py::test_expansion_excel_to_word[{spec.panel_id}]' -q",
                "synthetic": True,
                "expected_qa_status": "WARN",
            }
        ],
    }
    if genes:
        doc["derived_input"] = {
            **({"scope": "appendix_only"} if spec.has_hrd else {"membership_column": f"ExistInsmall{spec.gene_count}"}),
            "genes": genes,
            "provenance": f"Extracted from SHA-pinned {spec.panel_id} historical exemplar gene-list appendix (n={len(genes)}).",
        }
    return doc


def update_style_baseline_matrix(panel_id: str, template_id: str) -> None:
    matrix_path = ROOT / "backend/tests/template_style_baseline_matrix.yaml"
    data = yaml.safe_load(matrix_path.read_text(encoding="utf-8")) or {}
    entries = data.setdefault("templates", [])
    for entry in entries:
        if entry.get("panel_id") == panel_id and entry.get("template_id") == template_id:
            return
    entries.append(
        {
            "panel_id": panel_id,
            "template_id": template_id,
            "status": "draft",
            "default": True,
            "source_baseline": f"baselines/template_sources/{template_id}.json",
        }
    )
    matrix_path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def build_one(spec: PanelSpec, exemplars: dict[str, Any], schema_validator: Draft7Validator) -> dict[str, Any]:
    ex_info = exemplars.get(spec.panel_id)
    if not ex_info:
        raise ValueError(f"Missing exemplar entry for {spec.panel_id}")
    source_path = Path(ex_info["path"])
    if not source_path.is_file():
        raise FileNotFoundError(f"Exemplar file not found: {source_path}")
    exemplar_sha = sha256_file(source_path)

    panel_dir = ROOT / "panels" / spec.panel_id
    tpl_dir = panel_dir / "templates"
    tpl_dir.mkdir(parents=True, exist_ok=True)
    template_id = f"{spec.panel_id}_draft_v1"
    out_docx = tpl_dir / f"{template_id}.docx"

    with tempfile.TemporaryDirectory() as tmpdir:
        repaired_path = Path(tmpdir) / "repaired.docx"
        repair_docx(source_path, repaired_path)

        doc = Document(repaired_path)
        seed_tokens = extract_seed_pii_tokens(doc, source_path)
        genes = extract_panel_gene_list(doc, spec.gene_count)

        stats: dict[str, int] = {
            "basic_info": 0,
            "variants_2_1": 0,
            "targeted_drug_tips": 0,
            "biomarker_summary": 0,
            "hrd_summary": 0,
            "hrd_detail": 0,
            "pdl1": 0,
            "germline": 0,
            "immune_tables": 0,
            "mmr_table": 0,
            "nccn_table": 0,
            "guideline_table": 0,
            "hla_table": 0,
            "chemo_detail_bound": 0,
            "chemo_detail_neutralized": 0,
            "chemo_summary": 0,
            "qc_table": 0,
            "appendix_kept": 0,
            "drug_intro_kept": 0,
        }
        for tbl in doc.tables:
            variableize_table(tbl, spec, stats)

        part3_collapsed = collapse_part3_to_marker(doc)
        summary_vars = variableize_summary_paragraphs(doc, spec)
        pdl1_imgs_removed = scrub_static_pdl1_images(doc) if spec.has_pdl1 else 0
        insert_review_banner(doc)
        scrub_entire_document(doc, seed_tokens)
        stats["summary_prose_bound"] = summary_vars
        stats["pdl1_static_images_removed"] = pdl1_imgs_removed

        if pdl1_imgs_removed:
            _prune_unreferenced_images(doc)
        bind_review_results(doc, spec)
        clear_review_case_artwork(doc, spec)
        doc.save(out_docx)
        strip_core_properties_and_custom_xml(out_docx, seed_tokens)

    # Verify zero HARD hardcoded literals (including all discovered seed PII tokens)!
    scan_res = scan_docx(out_docx, sorted(seed_tokens))
    hard = scan_res.hard
    soft = scan_res.soft
    if hard:
        sample_hard = [(m.kind, m.part, m.value[:30], m.context[:40]) for m in hard[:8]]
        raise RuntimeError(f"{spec.panel_id}: {len(hard)} HARD literal leaks remain: {sample_hard}")

    # Verify zero seed PII tokens in entire output ZIP!
    with ZipFile(out_docx) as zf:
        blob = "\n".join(zf.read(n).decode("utf-8", "ignore") for n in zf.namelist() if n.endswith((".xml", ".rels")))
    leaked_seed = [t for t in seed_tokens if t in blob]
    if leaked_seed:
        raise RuntimeError(f"{spec.panel_id}: {len(leaked_seed)} seed PII tokens leaked into template!")
    if REVIEW_NOTICE not in blob:
        raise RuntimeError(f"{spec.panel_id}: visible review notice missing!")

    rules_map = write_panel_rules(panel_dir, spec, genes)
    write_qa_yaml(panel_dir, spec)
    panel_yaml_data = build_panel_yaml(spec, template_id, exemplar_sha, rules_map, genes)
    bind_review_contract(panel_yaml_data, out_docx)
    errors = list(schema_validator.iter_errors(panel_yaml_data))
    if errors:
        raise RuntimeError(f"{spec.panel_id}: panel.yaml schema errors: {[e.message for e in errors[:5]]}")

    (panel_dir / "panel.yaml").write_text(
        yaml.safe_dump(panel_yaml_data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    update_style_baseline_matrix(spec.panel_id, template_id)

    return {
        "panel_id": spec.panel_id,
        "wave": spec.wave,
        "family": spec.family,
        "template_id": template_id,
        "template_sha256": sha256_file(out_docx),
        "exemplar_sha256": exemplar_sha,
        "genes_extracted": len(genes),
        "part3_collapsed": part3_collapsed,
        "hard_findings": len(hard),
        "soft_findings": len(soft),
        "seed_tokens_scrubbed": len(seed_tokens),
        "table_stats": {k: v for k, v in stats.items() if v > 0},
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wave", type=int, choices=[1, 2, 3], help="Build all panels in a wave")
    parser.add_argument("--panels", nargs="*", help="Specific panel IDs to build")
    parser.add_argument(
        "--exemplars",
        type=Path,
        default=ROOT / ".work/panel-expansion-20261130/phase0_private_exemplars.json",
    )
    args = parser.parse_args()

    exemplars = json.loads(args.exemplars.read_text(encoding="utf-8"))
    schema = json.loads((ROOT / "docs/schemas/panel.schema.json").read_text(encoding="utf-8"))
    validator = Draft7Validator(schema)

    if args.panels:
        selected = [PANEL_SPECS[p] for p in args.panels]
    elif args.wave:
        selected = [s for s in PANEL_SPECS.values() if s.wave == args.wave]
    else:
        selected = list(PANEL_SPECS.values())

    results = []
    for spec in selected:
        res = build_one(spec, exemplars, validator)
        results.append(res)
        print(
            f"[PASS] {res['panel_id']:22s} wave={res['wave']} genes={res['genes_extracted']:4d} "
            f"part3={res['part3_collapsed']} HARD={res['hard_findings']} SOFT={res['soft_findings']} "
            f"tables={res['table_stats']}"
        )

    receipt_path = ROOT / ".work/panel-expansion-20261130" / f"build_receipt_wave{args.wave or 'custom'}.json"
    receipt_path.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"\nBuilt {len(results)} packages cleanly. Receipt -> {receipt_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
