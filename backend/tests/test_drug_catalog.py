import csv
import io

from app.services.drug_catalog import export_csv, inventory


def test_catalog_respects_panel_eligibility_and_preserves_grouped_text():
    rows = list(
        csv.DictReader(io.StringIO(export_csv(inventory("lung_588_pdl1")).decode("utf-8-sig")))
    )
    groups = {r["资料类型"] for r in rows}
    assert {"项目药物规则", "基础药物候选", "终稿药物解析", "基础药物解析"} <= groups
    assert all("关闭" in r["项目使用条件"] for r in rows if r["资料类型"] == "基础药物候选")
    assert any(
        "\n" in r["核苷酸变化"] and r["药物疗效解析"]
        for r in rows
        if r["资料类型"] == "终稿药物解析"
    )
    assert all(r["条目编号"] and r["查询项目"] == "lung_588_pdl1" for r in rows)


def test_export_quotes_excel_formulas():
    raw = export_csv([{"gene": "\t=2+2", "benefit": ["+药物", '文字,引号"']}])
    row = next(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    assert row["基因"] == "'=2+2"
    assert row["潜在获益药物及等级"] == "'+药物\n文字,引号\""
