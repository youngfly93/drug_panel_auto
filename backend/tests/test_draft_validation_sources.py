"""Validation must use the panel's actual input contract and match coding events."""
from types import SimpleNamespace

import pytest
from openpyxl import Workbook

from scripts.validate_lung_small_panel_drafts import expected_variants, variant_matches


@pytest.mark.parametrize("panel,flag,expected", [
    ("lung_588", None, ["TEST", "OTHER"]),
    ("lung_13", "member", ["TEST"]),
])
def test_variant_oracle_uses_only_declared_membership(tmp_path, panel, flag, expected):
    package = SimpleNamespace(panel_id=panel, raw={"derived_input": {"membership_column": flag}})
    book = Workbook()
    sheet = book.active
    sheet.title = "Variations"
    sheet.append(["ExistIn552", "Gene_Symbol", "cHGVS", "pHGVS_S", "member", "ExistInsmall588"])
    sheet.append(["Ⅱ类", "TEST", "c.1A>C", "*", 1, "annotation"])
    sheet.append(["Ⅰ类", "OTHER", "c.2G>T", "p.G1V", 0, 1])
    sheet.append([1, "OTHER", "c.3C>A", "p.G1V", 1, 1])
    book.save(tmp_path / "input.xlsx")
    assert [x["gene"] for x in expected_variants(tmp_path / "input.xlsx", package)] == expected


@pytest.mark.parametrize("coding,protein,display,ok", [
    ("c.10delT", "p.F4Lfs*3", "c.10del,\np.F4Lfs*3", True),
    ("c.10delT", "p.F4Lfs*3", "c.10delA,\np.F4Lfs*3", False),
    ("c.10delT", "p.F4Lfs*3", "c.10del,\np.F4Lfs*31", False),
    ("c.21+1G>T", "*", "c.21+1G>T", True),
    ("c.21+1G>T", "*", "c.21+2G>T", False),
])
def test_draft_preserves_coding_identity(coding, protein, display, ok):
    expected = {"gene": "TEST", "c_hgvs": coding, "p_hgvs": protein}
    assert variant_matches(expected, [SimpleNamespace(text=x) for x in ["TEST", display]]) is ok
