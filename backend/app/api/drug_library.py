"""Panel-specific drug library and governed historical extracts."""

from fastapi import APIRouter, HTTPException, Query, Response

from app.services.drug_catalog import export_csv, inventory

router = APIRouter(prefix="/knowledge/drugs", tags=["knowledge"])


@router.get("/export")
def export_drugs(panel_id: str = Query(..., pattern=r"^[a-zA-Z0-9_-]{1,80}$")):
    try:
        data = export_csv(inventory(panel_id))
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
