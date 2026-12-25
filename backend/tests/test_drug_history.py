import csv
import io

import pytest
from docx import Document
from docx.oxml import OxmlElement
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lxml import etree
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.api.router import api_router
from app.database import Base, get_db
from app.dependencies import get_current_user
from app.models import AuditLog, DrugCandidate, DrugSource, User
from app.services.drug_extract import extract

PANEL = "lung_588_pdl1"
PARAMS = {"panel_id": PANEL, "diagnosis": "肺腺癌"}
ROOT = "/api/v1/knowledge/drugs"


def word(drug="示例甲（A）", *, grouped=False, extra="", dx="肺腺癌", transcript="NM_000001.2"):
    doc = Document()
    info = doc.add_table(rows=1, cols=4)
    for c, value in zip(info.rows[0].cells, ["姓名：", "模拟姓名甲", "临床诊断：", dx]):
        c.text = value
    table = doc.add_table(rows=1, cols=5)
    for c, v in zip(
        table.rows[0].cells, ["基因", "转录本号", "突变位点", "潜在获益靶向药物", "可能耐药药物"]
    ):
        c.text = v
    for c, v in zip(
        table.add_row().cells, ["DEMO", transcript, "c.1A>G，p.K1R", drug, "示例乙（C）"]
    ):
        c.text = v
    heading = "DEMO：c.1A>G，p.K1R"
    if grouped:
        table.add_row().cells[2].text = "c.2A>C,p.K2T"
        for j in [0, 1, 3, 4]:
            table.cell(1, j).merge(table.cell(2, j))
        heading += "&DEMO：c.2A>C，p.K2T"
    for v in [
        "DEMO：c.1A>G，p.K1R；10%",
        "基因变异解析：",
        "模拟变异解析。",
        heading + "突变相应靶向药物",
        "示例甲",
        "基因变异与药物关联分析：",
        "模拟关联。" + extra,
        "药物疗效临床解析：",
        "模拟解析[12345678]。",
        "阅读说明",
        "此段不导入",
    ]:
        doc.add_paragraph(v)
    raw = io.BytesIO()
    doc.save(raw)
    return raw.getvalue()


@pytest.fixture
def client(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'sample.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)

    def db():
        with factory() as s:
            yield s

    actor = User(id=1, role="operator")
    app = FastAPI()
    app.include_router(api_router)
    app.dependency_overrides[get_db] = db
    app.dependency_overrides[get_current_user] = lambda: actor
    with TestClient(app) as http:
        yield http, actor, factory
    engine.dispose()


def upload(http, *docs):
    return http.post(
        ROOT + "/import", data=PARAMS, files=[("files", ("synthetic.docx", doc)) for doc in docs]
    ).json()


def review(http, row, status, **kw):
    return http.post(
        ROOT + "/review/" + row["id"],
        json={
            "version": row["version"],
            "status": status,
            "reason": "已核对模拟原文",
            "verified": True,
            **kw,
        },
    )


def serialize(doc):
    output = io.BytesIO()
    doc.save(output)
    return output.getvalue()


@pytest.mark.parametrize("paragraph_sizes", [(5,), (1, 2, 2)], ids=["one-paragraph", "mixed"])
def test_history_final_word_breaks_survive_review_and_export(client, paragraph_sizes):
    # 两份终稿中同一药物格的段落与软换行分布，去除病例和真实用药信息。
    lines = ["甲（C）", "甲+乙（C）", "丙（C）", "丙+甲（C）", "丁（C）"]
    doc = Document(io.BytesIO(word(grouped=True)))
    cell = doc.tables[1].cell(1, 3)
    cell.text = ""
    offset = 0
    for size in paragraph_sizes:
        p = cell.add_paragraph() if offset else cell.paragraphs[0]
        for index, line in enumerate(lines[offset : offset + size]):
            if index:
                p.add_run().add_break()
            p.add_run(line[:1]).bold = True
            p.add_run(line[1:])
        offset += size
    caution = doc.tables[1].cell(1, 4)
    caution.text = "戊（C）"
    caution.paragraphs[0].add_run()._r.append(OxmlElement("w:cr"))
    caution.paragraphs[0].add_run("己+庚（C）")
    http, actor, _ = client
    assert upload(http, serialize(doc))[0]["added"] == 1
    actor.role = "knowledge_manager"
    (row,) = http.get(ROOT + "/queue", params=PARAMS).json()["items"]
    assert len(row["loci"]) == 2
    assert row["benefit"] == "\n".join(lines)
    assert row["caution"] == "戊（C）\n己+庚（C）"
    assert review(http, row, "approved").status_code == 200
    response = http.get(ROOT + "/export", params={"panel_id": PANEL})
    records = csv.DictReader(io.StringIO(response.content.decode("utf-8-sig")))
    (record,) = [r for r in records if r["资料类型"] == "历史审核资料"]
    assert record["潜在获益药物及等级"] == row["benefit"]
    assert record["耐药或慎用药物及等级"] == row["caution"]


def test_draft_rejected_before_any_rows_even_in_mixed_batch(client):
    http, _, factory = client
    doc = Document(io.BytesIO(word(dx="肺癌")))
    doc.tables[1].add_row().cells[0].text = "ANOTHER"
    for cell, value in zip(
        doc.tables[1].rows[-1].cells[1:], ["NM_000002.1", "c.3T>A,p.C1S", "丙（C）", "--"]
    ):
        cell.text = value
    assert len(extract(serialize(doc), PANEL, "肺癌")[0]) == 2
    doc.add_paragraph("当前报告为待审").add_run("核\n草 稿。")
    results = http.post(
        ROOT + "/import",
        data={"panel_id": PANEL, "diagnosis": "肺癌"},
        files=[
            ("files", ("renamed.docx", serialize(doc))),
            ("files", ("模拟姓名甲_草稿版.docx", word(dx="肺癌"))),
            ("files", ("final.docx", word(dx="肺癌"))),
        ],
    ).json()
    for rejected in results[:2]:
        assert "草稿" in rejected["error"] and "模拟姓名" not in rejected["error"]
        assert "added" not in rejected
    assert results[2]["added"] == 1
    with factory() as db:
        assert db.query(DrugSource).count() == 1
        assert db.query(DrugCandidate).one().status == "pending"


@pytest.mark.parametrize("location", ["header", "footer", "textbox", "watermark"])
def test_draft_notices_outside_extracted_drug_rows(location):
    doc = Document(io.BytesIO(word()))
    if location == "watermark":
        pict = OxmlElement("w:pict")
        etree.SubElement(pict, "{urn:schemas-microsoft-com:vml}textpath", string="DRAFT")
        doc.sections[0].header.paragraphs[0].add_run()._r.append(pict)
    elif location == "textbox":
        box = OxmlElement("w:txbxContent")
        doc.add_paragraph().add_run()._r.append(box)
        for tag in ["p", "r", "t"]:
            child = OxmlElement("w:" + tag)
            box.append(child)
            box = child
        box.text = "报告组评审候选稿"
    else:
        part = getattr(doc.sections[0], location)
        part.paragraphs[0].add_run("非临床交付")
    with pytest.raises(ValueError, match="草稿"):
        extract(serialize(doc), PANEL, "肺腺癌")


def test_manual_break_cannot_hide_identifier():
    assert extract(word(extra="模拟姓\n名甲"), PANEL, "肺腺癌") == ([], 1)


def test_preserve_combined_loci_and_boundaries():
    rows, skipped = extract(word(grouped=True), PANEL, "肺腺癌")
    assert len(rows) == 1 and not skipped
    r = rows[0]
    assert [x["c"] for x in r["loci"]] == ["c.1A>G", "c.2A>C"]
    assert r["analysis"] == "模拟变异解析。"
    assert r["blocks"] == [
        {"drug": "示例甲", "relation": "模拟关联。", "clinical": "模拟解析[12345678]。"}
    ]
    assert "模拟姓名" not in str(rows)
    assert extract(word(extra="样本编号：LZ123456"), PANEL, "肺腺癌") == ([], 1)
    with pytest.raises(ValueError):
        extract(word(), PANEL, "肺鳞癌")
    with pytest.raises(ValueError):
        extract(word(), "crc_358_msi", "肺腺癌")


def test_batch_duplicate_conflict_governance_and_revocation(client):
    http, actor, factory = client
    sample = word()
    results = upload(http, sample, b"broken", sample, word("示例丙（C）"), word(dx="肺鳞癌"))
    assert results[0]["added"] == 1 and "error" in results[1] and results[2]["duplicate"] == 1
    assert results[3]["conflict"] == 1 and "error" in results[4]
    assert http.get(ROOT + "/queue", params=PARAMS).status_code == 403
    with factory() as db:
        assert db.query(DrugSource).count() == 2
        assert db.query(DrugCandidate).count() == 2
        assert db.query(DrugCandidate).filter_by(status="approved").count() == 0
        assert "synthetic.docx" not in str([r.details for r in db.query(AuditLog)])
    actor.role = "knowledge_manager"
    queue = http.get(ROOT + "/queue", params=PARAMS).json()
    a, b = queue["items"]
    assert a["conflicts"] == [b["id"][:12]]
    actor.role = "operator"
    assert review(http, a, "approved").status_code == 403
    actor.role = "knowledge_manager"
    assert review(http, a, "approved", verified=False).status_code == 422
    active = review(http, a, "approved").json()
    assert review(http, b, "approved").status_code == 409
    assert review(http, a, "revoked").status_code == 409
    assert review(http, active, "revoked").status_code == 200
    assert review(http, b, "approved").status_code == 200
    with factory() as db:
        assert db.query(DrugCandidate).filter_by(status="approved").one().id == b["id"]
        assert db.query(AuditLog).filter_by(action="drug_review").count() == 3


def test_search_requires_every_locus_and_governance(client):
    http, actor, _ = client
    actor.role = "knowledge_manager"
    upload(http, word(grouped=True))

    def lookup(query, dx="肺腺癌"):
        return http.post(ROOT + "/lookup", json={**PARAMS, "query": query, "diagnosis": dx}).json()[
            "items"
        ]

    one = "DEMO NM_000001.2 c.1A>G p.K1R"
    both = one + "\nDEMO NM_000001.2 c.2A>C p.K2T"
    assert not lookup(both)
    a = http.get(ROOT + "/queue", params=PARAMS).json()["items"][0]
    active = review(http, a, "approved").json()
    assert lookup("DEMO")[0]["match"] == "related"
    assert lookup(one)[0]["match"] == "related"
    assert not lookup(both, "肺鳞癌")
    assert not lookup("DEMO NM_000001.1 c.1A>G p.K1R")
    assert lookup(both)[0]["match"] == "exact"
    assert review(http, active, "revoked").status_code == 200
    assert not lookup(both)
    project = lookup("EGFR NM_005228.5 c.2582T>A p.L861Q")[0]
    assert project["source"] == "项目规则" and project["notice"] and project["blocks"]
    assert not lookup("EGFR NM_005228.5 c.2582T>A p.L861Q", "小细胞肺癌")


def test_report_integration_preserves_evidence_and_revocation(client):
    from copy import deepcopy

    from reportgen.core.case_result import fingerprint
    from reportgen.models.report_data import ReportData
    from reportgen.rules.reviewed_history import bind_history

    from app.services.drug_search import report_matches

    http, actor, factory = client
    actor.role = "knowledge_manager"
    upload(http, word())
    item = http.get(ROOT + "/queue", params=PARAMS).json()["items"][0]
    active = review(http, item, "approved").json()
    var = {
        "gene": "DEMO",
        "transcript": "NM_000001.2",
        "cHGVS": "c.1A>G",
        "pHGVS": "p.K1R",
        "benefit_drugs": "示例甲（A）",
        "caution_drugs": "示例乙（C）",
    }
    data = ReportData(
        context={"clinical_diagnosis": "肺腺癌", "variants": [var], "drug_related_count": 1}
    )

    def prepare(source=data, panel=PANEL, isolated=False):
        copy = deepcopy(source)
        with factory() as db:
            bind_history(
                copy,
                panel,
                lambda p, d: report_matches(db, p, d),
                policy={"enabled": True},
                isolate=isolated,
                allow_word=True,
            )
        return copy

    current = prepare()
    assert current.get_table("reviewed_drug_matches")[0]["id"] == item["id"]
    assert current.get_field("drug_related_count") == 1
    assert current.get_table("variants") == [var]
    assert not prepare(panel="lung_588").get_table("reviewed_drug_matches")
    assert not prepare(isolated=True).get_table("reviewed_drug_matches")
    for field, value in [
        ("clinical_diagnosis", "肺鳞癌"),
        ("diagnosis_review", {"state": "conflict"}),
        ("variants", [{**var, "transcript": "NM_000001.1"}]),
        ("variants", [{**var, "pHGVS": ""}]),
    ]:
        other = deepcopy(data)
        other.set_field(field, value)
        assert not prepare(other).get_table("reviewed_drug_matches")
    review(http, active, "revoked")
    assert not prepare().get_table("reviewed_drug_matches")
    assert fingerprint(current.context) != fingerprint(prepare().context)


def test_word_fills_only_aligned_placeholder_and_isolates_foreign_text():
    from reportgen.models.report_data import ReportData
    from reportgen.rules.reviewed_history import bind_history

    row = {
        "id": "example",
        "panel_id": PANEL,
        "gene": "DEMO",
        "dx_verified": True,
        "status": "approved",
        "benefit": "示例甲（A）",
        "caution": "",
        "loci": [{"transcript": "NM_000001.2", "c": "c.1A>G", "p": "p.K1R"}],
        "blocks": [{"drug": "示例甲", "relation": "关联说明", "clinical": "解析正文"}],
    }

    def run(drug="示例甲（A）", title="【待报告组审】", terms=None):
        v = {
            "gene": "DEMO",
            "transcript": "NM_000001.2",
            "cHGVS": "c.1A>G",
            "pHGVS": "p.K1R",
            "benefit_drugs": drug,
        }
        data = ReportData(
            context={"variants": [v], "drug_analysis_sections": [dict(v, drug_name=title)]}
        )
        bind_history(
            data,
            PANEL,
            lambda p, d: [row],
            policy={"cross_cancer_residual_scan": {"terms": terms}},
            isolate=False,
            allow_word=True,
        )
        return data

    assert run().get_table("drug_benefit_sections")[0]["clinical"] == "解析正文"
    assert not run("示例甲（C）").get_table("reviewed_drug_matches")[0]["in_word"]
    assert not run(title="已有证据").get_table("reviewed_drug_matches")[0]["in_word"]
    assert not run(terms=["解析正文"]).get_table("reviewed_drug_matches")


def test_never_reduce_partial_merged_group_or_copy_unverified():
    from app.services.drug_search import match, parse_query

    doc = Document(io.BytesIO(word(grouped=True)))
    doc.tables[1].cell(2, 2).text = "p.?"
    raw = io.BytesIO()
    doc.save(raw)
    assert extract(raw.getvalue(), PANEL, "肺腺癌") == ([], 1)
    row = extract(word(dx=""), PANEL, "肺腺癌")[0][0]
    assert match(row, parse_query("DEMO NM_000001.2 c.1A>G p.K1R")) == "related"
    assert extract(word(extra="【待报告组审】"), PANEL, "肺腺癌") == ([], 1)


def test_accept_separate_nucleotide_and_protein_columns():
    doc = Document()
    table = doc.add_table(rows=2, cols=5)
    for r, values in zip(
        table.rows,
        [
            ["基因", "核苷酸变化", "氨基酸变化", "转录本", "潜在获益药物"],
            ["DEMO", "c.1A>G", "p.K1R", "NM_000001.2", "示例甲（A）"],
        ],
    ):
        for cell, text in zip(r.cells, values):
            cell.text = text
    raw = io.BytesIO()
    doc.save(raw)
    result, skipped = extract(raw.getvalue(), PANEL, "肺腺癌")
    assert skipped == 0 and result[0]["loci"][0]["transcript"] == "NM_000001.2"


def test_generation_checks_ihc_diagnosis_before_loading_history(monkeypatch):
    from types import SimpleNamespace

    from reportgen.core import report_generator as rg
    from reportgen.models.report_data import ReportData

    from app.services.knowledge_service import _get_panel_package

    generator = rg.ReportGenerator()
    monkeypatch.setattr(generator, "build_gene_knowledge_provider", lambda *a, **k: None)
    enhancer = SimpleNamespace(enhance=lambda data, *a, **k: data)
    monkeypatch.setattr(rg, "get_enhancer", lambda key: enhancer)
    observed = []

    def capture(panel_id, data):
        observed.append(data.get_field("diagnosis_review"))
        return []

    generator.reviewed_drug_provider = capture
    sheet = {"source": "ihc_workbook", "sheet": 1, "row": 2, "diagnosis": "肺鳞癌"}
    state = rg._GenerationState(
        "",
        "",
        "",
        canonical_project_type=PANEL,
        panel_package=_get_panel_package(PANEL),
        excel_data=SimpleNamespace(metadata={"ihc_record": sheet}, get_table_data=lambda key: []),
        report_data=ReportData(context={"clinical_diagnosis": "肺腺癌"}),
        template_identity={"template_id": "lung_588_pdl1_final_v2"},
    )
    generator._stage_panel_rule_execution(SimpleNamespace(metrics={}), state)
    assert observed and observed[0] and observed[0]["state"] == "conflict"
