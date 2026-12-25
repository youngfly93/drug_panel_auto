"""Historical drug extracts are immutable. New content is a separate review decision."""

import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import AuditLog, DrugCandidate, DrugSource
from app.services.drug_extract import SENSITIVE, extract


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def _audit(db, user_id, action, resource, **details):
    db.add(
        AuditLog(
            user_id=user_id,
            action=action,
            resource_type="drug_candidate",
            resource_id=resource,
            details=json.dumps(details, ensure_ascii=False),
        )
    )


def ingest(db: Session, user_id: int, panel: str, diagnosis: str, raw: bytes):
    rows, skipped = extract(raw, panel, diagnosis)
    source = hashlib.sha256(raw).hexdigest()
    counts = dict(added=0, duplicate=0, conflict=0, skipped=skipped)
    for row in rows:
        location = row.pop("location")
        loci = sorted((x["transcript"], x["c"], x["p"]) for x in row["loci"])
        scope = _digest([panel, diagnosis, row["gene"], loci])
        key = _digest([scope, row])
        if db.get(DrugCandidate, key):
            counts["duplicate"] += 1
        else:
            conflict = db.scalar(
                select(DrugCandidate.id)
                .filter_by(scope=scope)
                .where(DrugCandidate.status.in_(["pending", "approved"]))
            )
            counts["conflict"] += int(bool(conflict))
            db.add(
                DrugCandidate(
                    id=key,
                    panel_id=panel,
                    diagnosis=diagnosis,
                    gene=row["gene"],
                    scope=scope,
                    payload=row,
                    imported_by=user_id,
                )
            )
            counts["added"] += 1
        if not db.get(DrugSource, (key, source)):
            db.add(DrugSource(candidate_id=key, document_hash=source, location=location))
        db.flush()
    _audit(db, user_id, "drug_import", source, panel=panel, **counts)
    return counts


def view(row, *, manager=False):
    result = dict(
        id=row.id,
        panel_id=row.panel_id,
        diagnosis=row.diagnosis,
        status=row.status,
        version=row.version,
        **row.payload,
    )
    if manager:
        result.update(reason=row.reason, reviewed_at=row.reviewed_at, reviewed_by=row.reviewed_by)
    return result


def queue(db, panel, diagnosis, status, gene, page):
    query = select(DrugCandidate).filter_by(panel_id=panel, diagnosis=diagnosis)
    if status != "all":
        query = query.filter_by(status=status)
    if gene:
        query = query.filter_by(gene=gene.upper())
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    rows = list(
        db.scalars(
            query.order_by(DrugCandidate.created_at.desc(), DrugCandidate.id)
            .offset((page - 1) * 20)
            .limit(20)
        )
    )
    sources = {}
    for s in db.scalars(
        select(DrugSource).where(DrugSource.candidate_id.in_([r.id for r in rows]))
    ):
        sources.setdefault(s.candidate_id, []).append(f"{s.document_hash[:12]} · {s.location}")
    others = {}
    for other in db.scalars(
        select(DrugCandidate).where(
            DrugCandidate.scope.in_([r.scope for r in rows]),
            DrugCandidate.status.in_(["pending", "approved"]),
        )
    ):
        others.setdefault(other.scope, []).append(other.id)
    return {
        "total": total,
        "items": [
            dict(
                **view(r, manager=True),
                sources=sources.get(r.id, []),
                conflicts=[k[:12] for k in others.get(r.scope, []) if k != r.id],
            )
            for r in rows
        ],
    }


def decide(db, user_id, row, version, status, reason):
    transitions = {
        "pending": {"approved", "rejected"},
        "approved": {"revoked"},
        "revoked": {"pending"},
        "rejected": {"pending"},
    }
    if row.version != version or status not in transitions.get(row.status, set()):
        raise ValueError("记录已变更，请刷新后再审核")
    if len(reason.strip()) < 3 or SENSITIVE.search(reason):
        raise ValueError("请填写不含身份信息的审核依据")
    if status == "approved" and db.scalar(
        select(DrugCandidate.id).filter_by(active_scope=row.scope)
    ):
        raise ValueError("本组位点已有审核版本，请先核查差异并撤销旧版")
    _audit(
        db,
        user_id,
        "drug_review",
        row.id,
        previous=row.status,
        decision=status,
        version=version,
        reason=reason.strip(),
    )
    row.active_scope = row.scope if status == "approved" else None
    row.status = status
    row.reviewed_by = user_id
    row.reviewed_at = datetime.now(timezone.utc)
    row.reason = reason.strip()
    db.flush()


def approved(db, panel, diagnosis, genes):
    return [
        view(r)
        for r in db.scalars(
            select(DrugCandidate)
            .filter_by(panel_id=panel, diagnosis=diagnosis, status="approved")
            .where(DrugCandidate.gene.in_(genes), DrugCandidate.active_scope == DrugCandidate.scope)
            .order_by(DrugCandidate.gene, DrugCandidate.id)
        )
    ]


def history_inventory(db, panel):
    for r in db.scalars(
        select(DrugCandidate)
        .filter_by(panel_id=panel, status="approved")
        .order_by(DrugCandidate.gene, DrugCandidate.id)
    ):
        p = r.payload
        yield dict(
            layer="历史审核资料",
            gene=r.gene,
            transcript=[x["transcript"] for x in p["loci"]],
            c_hgvs=[x["c"] for x in p["loci"]],
            p_hgvs=[x["p"] for x in p["loci"]],
            cancer=r.diagnosis,
            benefit=p["benefit"],
            caution=p["caution"],
            drug=[b["drug"] for b in p["blocks"]],
            relation=[b["relation"] for b in p["blocks"]],
            clinical=[b["clinical"] for b in p["blocks"]],
            analysis=p["analysis"],
            use="同项目及诊断，整组位点匹配后复核",
            review=r.status,
            panel=panel,
            source="历史报告审核库",
            revision=r.version,
            id=r.id,
        )
