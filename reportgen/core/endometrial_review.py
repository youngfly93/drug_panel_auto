"""Transcribe the endometrial panel's two source tables without deriving a subtype."""
from typing import Any

import yaml

from reportgen.models.report_data import ReportData


def _value(row, *keys):
    for key in keys:
        value = row.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return "未提供"


def _observation(row, gene):
    coding = _value(row, "cHGVS", "碱基突变")
    protein = _value(row, "pHGVS_S", "pHGVS_A", "氨基酸突变")
    return {
        "gene": gene,
        "transcript": _value(row, "Transcript", "转录本号"),
        "chromosome": _value(row, "Chr", "染色体"),
        "exon": _value(row, "ExIn_ID", "外显子"),
        "coding": coding, "protein": protein,
        "locus": "\n".join(v for v in (coding, protein) if v != "未提供") or "未提供",
        "kind": _value(row, "Function", "突变类型"),
        "frequency": _value(row, "Freq(%)", "频率(%)").removesuffix("%"),
        "genotype": _value(row, "Genotype", "基因型"),
        "benefit": _value(row, "潜在获益药物"),
        "caution": _value(row, "可能耐药或慎重药物"),
    }


class EndometrialReviewEnhancer:
    """Use only original observations and the exact reviewed template's gene appendix."""

    def enhance(self, report_data: ReportData, excel_data: Any, *,
                panel_package: Any, **kwargs: Any) -> ReportData:
        rule = yaml.safe_load(panel_package.resolve_rule_file("assayed_genes").read_text())
        genes = set(rule["genes"])
        if len(genes) != 29 or rule["panel_id"] != panel_package.panel_id:
            raise ValueError("子宫内膜癌模板的检测范围配置不完整。")
        counts = {}
        for sheet, field in (("Variations", "endo_variants"), ("Hereditary_tumor", "endo_germline")):
            rows = excel_data.get_table_data(sheet) or []
            columns = (excel_data.metadata.get("table_columns") or {}).get(sheet, [])
            flagged = "ExistInsmall29" in columns or any("ExistInsmall29" in r for r in rows)
            selected = []
            unknown = 0
            for row in rows:
                if flagged and row.get("ExistInsmall29") not in (1, "1", True):
                    continue
                gene = _value(row, "Gene_Symbol", "Gene", "基因名称", "基因").upper()
                if gene not in genes:
                    unknown += 1
                    continue
                selected.append(_observation(row, gene))
            counts[sheet] = {"source_rows": len(rows), "member_rows": len(selected),
                             "unverified_rows": unknown}
            report_data.set_table(field, selected)
        report_data.metadata["panel_input_scope"] = {
            "panel_id": panel_package.panel_id, "tables": counts,
        }
        report_data.set_table("variants", report_data.get_table("endo_variants"))
        report_data.set_table("targeted_drug_tips", [])
        report_data.set_field("msi_result", _value(excel_data.single_values, "MSI状态", "msi_status"))
        return report_data
