"""Panel-specific drug library and governed historical extracts."""

from itertools import chain
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.database import get_db
from app.dependencies import require_knowledge_manager, require_user
from app.models import DrugCandidate, User
from app.services import drug_review as review
from app.services.drug_catalog import export_csv, inventory
from app.services.drug_extract import LIMIT, diagnoses, reject_draft
from app.services.knowledge_service import _get_panel_package

router = APIRouter(prefix="/knowledge/drugs", tags=["knowledge"])


@router.get("/export")
def export_drugs(
    db: Session = Depends(get_db), panel_id: str = Query(..., pattern=r"^[a-zA-Z0-9_-]{1,80}$")
):
    try:
        data = export_csv(chain(inventory(panel_id), review.history_inventory(db, panel_id)))
    except KeyError:
        raise HTTPException(404, "找不到该项目") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return Response(
        data,
        media_type="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="drug-library-{panel_id}.csv"',
            "Cache-Control": "no-store",
        },
    )


def check_panel(panel_id: str):
    try:
        _get_panel_package(panel_id)
    except KeyError:
        raise HTTPException(404, "未知项目") from None
    return diagnoses(panel_id)


@router.get("/diagnoses")
def options(panel_id: str):
    return check_panel(panel_id)


@router.post("/import")
def import_history(
    panel_id: str = Form(...),
    diagnosis: str = Form(...),
    files: list[UploadFile] = File(...),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    if diagnosis not in check_panel(panel_id):
        raise HTTPException(422, "请核对项目与诊断")
    if len(files) > 10 or sum(f.size or 0 for f in files) > 120 * 1024 * 1024:
        raise HTTPException(413, "每批最多 10 份，共 120 MB")
    results = []
    for i, f in enumerate(files, 1):
        result = {"index": i}
        try:
            if not (f.filename or "").lower().endswith(".docx"):
                raise ValueError("仅支持 .docx 文件")
            reject_draft(f.filename)
            if (f.size or 0) > LIMIT:
                raise ValueError("单个文件不能超过 40 MB")
            counts = review.ingest(db, user.id, panel_id, diagnosis, f.file.read(LIMIT + 1))
            db.commit()
            result.update(counts)
            if not counts["added"] and not counts["duplicate"]:
                result["error"] = "没有可入库的位点药物行，请检查表头、位点及脱敏情况"
        except ValueError as exc:
            db.rollback()
            result["error"] = str(exc)
        except IntegrityError:
            db.rollback()
            result["error"] = "另一人刚导入相同资料，请重试"
        results.append(result)
    return results


@router.get("/queue")
def candidates(
    panel_id: str,
    diagnosis: str,
    status: Literal["all", "pending", "approved", "rejected", "revoked"] = "pending",
    gene: str = Query("", max_length=40),
    page: int = Query(1, ge=1),
    user: User = Depends(require_knowledge_manager),
    db: Session = Depends(get_db),
):
    return review.queue(db, panel_id, diagnosis, status, gene, page)


class Decision(BaseModel):
    version: int = Field(ge=1)
    status: Literal["approved", "rejected", "revoked", "pending"]
    reason: str = Field(min_length=3, max_length=300)
    verified: bool = False


@router.post("/review/{candidate_id}")
def decide(
    candidate_id: str,
    decision: Decision,
    user: User = Depends(require_knowledge_manager),
    db: Session = Depends(get_db),
):
    row = db.get(DrugCandidate, candidate_id)
    if not row:
        raise HTTPException(404, "条目不存在")
    if decision.status == "approved" and not decision.verified:
        raise HTTPException(422, "请先核对项目、适用范围、证据和去标识情况")
    try:
        review.decide(db, user.id, row, decision.version, decision.status, decision.reason)
        db.commit()
        return {"id": row.id, "status": row.status, "version": row.version}
    except (IntegrityError, StaleDataError, ValueError) as exc:
        db.rollback()
        raise HTTPException(
            409, str(exc) if isinstance(exc, ValueError) else "已有其他审核操作，请刷新"
        ) from None


class Search(BaseModel):
    panel_id: str = Field(min_length=1, max_length=80)
    diagnosis: str = Field(min_length=1, max_length=60)
    query: str = Field(min_length=1, max_length=12000)


@router.post("/lookup")
def lookup(payload: Search, db: Session = Depends(get_db)):
    from app.services.drug_search import search

    if payload.diagnosis not in check_panel(payload.panel_id):
        raise HTTPException(422, "请核对项目与诊断")
    try:
        return search(db, payload.panel_id, payload.diagnosis, payload.query)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
