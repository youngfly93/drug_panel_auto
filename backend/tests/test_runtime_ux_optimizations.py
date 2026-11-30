from __future__ import annotations

import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api import ops as ops_api  # noqa: E402
from app.config import settings  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import SafeGZipMiddleware, SPAStaticFiles  # noqa: E402
from app.services import libreoffice_listener as lo  # noqa: E402


def test_lo_profile_dir_respects_env_override(tmp_path: Path, monkeypatch) -> None:
    custom = tmp_path / "custom-lo-profile"
    monkeypatch.setenv("REPORTGEN_LO_PROFILE_DIR", str(custom))
    assert lo._resolve_profile_root() == custom


def test_lo_start_listener_reclaims_stale_listener_and_binds_port(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("REPORTGEN_LO_LISTENER_PORT", raising=False)
    monkeypatch.setattr(lo, "_listener_proc", None)
    monkeypatch.setattr(lo, "_attached_port", None)
    monkeypatch.setattr(
        lo.shutil,
        "which",
        lambda name: "/usr/bin/soffice" if name == "soffice" else None,
    )

    port_states = iter([False, True])
    monkeypatch.setattr(lo, "_port_free", lambda _port: next(port_states))

    reclaim_calls: list[tuple[int, Path]] = []

    def fake_reclaim(port: int, profile: Path) -> bool:
        reclaim_calls.append((port, profile))
        return True

    monkeypatch.setattr(lo, "_reclaim_stale_listener", fake_reclaim)
    monkeypatch.setattr(
        lo,
        "initialize_libreoffice_profile",
        lambda _dir, require_available=True: {"ok": True},
    )

    spawned: list[list[str]] = []

    class DummyProc:
        pid = 42424

        def poll(self):
            return None

    def fake_popen(cmd, **_kwargs):
        spawned.append(list(cmd))
        return DummyProc()

    monkeypatch.setattr(lo.subprocess, "Popen", fake_popen)

    profile_dir = tmp_path / "lo-profile"
    lo.start_listener(port=2202, profile_root=profile_dir)

    assert len(reclaim_calls) == 1
    assert reclaim_calls[0][0] == 2202
    assert len(spawned) == 1
    assert lo.os.environ.get("REPORTGEN_LO_LISTENER_PORT") == "2202"
    status = lo.get_listener_status(default_port=2202)
    assert status["running"] is True
    assert status["attached"] is True
    assert status["fallback_mode"] is False
    assert status["managed_pid"] == 42424

    # Cleanup module globals
    monkeypatch.setattr(lo, "_listener_proc", None)
    monkeypatch.setattr(lo, "_attached_port", None)
    monkeypatch.delenv("REPORTGEN_LO_LISTENER_PORT", raising=False)


def test_lo_start_listener_attaches_to_existing_when_reclaim_skipped(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.delenv("REPORTGEN_LO_LISTENER_PORT", raising=False)
    monkeypatch.setattr(lo, "_listener_proc", None)
    monkeypatch.setattr(lo, "_attached_port", None)
    monkeypatch.setattr(
        lo.shutil,
        "which",
        lambda name: "/usr/bin/soffice" if name == "soffice" else None,
    )
    monkeypatch.setattr(lo, "_port_free", lambda _port: False)
    monkeypatch.setattr(lo, "_find_owned_listener_pids", lambda _port, _markers: [9999])
    monkeypatch.setattr(lo, "_port_listening", lambda _port: True)

    lo.start_listener(port=2202, profile_root=tmp_path / "lo", reclaim_stale=False)

    assert lo.os.environ.get("REPORTGEN_LO_LISTENER_PORT") == "2202"
    status = lo.get_listener_status(default_port=2202)
    assert status["running"] is True
    assert status["attached"] is True
    assert status["fallback_mode"] is False

    monkeypatch.setattr(lo, "_attached_port", None)
    monkeypatch.delenv("REPORTGEN_LO_LISTENER_PORT", raising=False)


def test_lo_status_reports_detached_fallback_mode(monkeypatch) -> None:
    monkeypatch.delenv("REPORTGEN_LO_LISTENER_PORT", raising=False)
    monkeypatch.setattr(lo, "_listener_proc", None)
    monkeypatch.setattr(lo, "_attached_port", None)
    monkeypatch.setattr(lo, "_port_listening", lambda _port: True)

    status = lo.get_listener_status(default_port=2202)
    assert status["running"] is True
    assert status["attached"] is False
    assert status["fallback_mode"] is True


def test_ops_status_alerts_when_libreoffice_listener_is_detached(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "storage_root", tmp_path / "storage")
    runtime_dir = tmp_path / "runtime"
    backup_dir = tmp_path / "backups"
    (runtime_dir / "logs").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("RG_WEB_RUNTIME_DIR", str(runtime_dir))
    monkeypatch.setenv("RG_WEB_BACKUP_DIR", str(backup_dir))
    monkeypatch.setattr(
        ops_api,
        "_libreoffice_listener_status",
        lambda: {
            "checked": True,
            "running": True,
            "attached": False,
            "port": 2202,
            "managed_pid": None,
            "fallback_mode": True,
        },
    )

    engine = create_engine(
        f"sqlite:///{tmp_path / 'ops_detached.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)

    def override_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app = FastAPI()
    app.include_router(ops_api.router, prefix="/api/v1")
    app.dependency_overrides[get_db] = override_db

    with TestClient(app) as client:
        res = client.get("/api/v1/admin/ops/status")

    assert res.status_code == 200
    data = res.json()["data"]
    alert_ids = {item["id"] for item in data["alerts"]}
    assert "libreoffice.listener.detached" in alert_ids
    assert data["runtime"]["libreoffice_listener"]["attached"] is False


def test_safe_gzip_compresses_json_but_preserves_range_and_downloads() -> None:
    app = FastAPI()
    app.add_middleware(SafeGZipMiddleware, minimum_size=128)

    @app.get("/api/v1/sample-json")
    def sample_json():
        return JSONResponse({"items": [{"index": i, "text": "reportgen" * 10} for i in range(20)]})

    @app.get("/api/v1/reports/t1/download")
    def sample_download():
        return Response(content=b"PK\x03\x04" + b"a" * 2048, media_type="application/octet-stream")

    with TestClient(app) as client:
        json_res = client.get("/api/v1/sample-json", headers={"Accept-Encoding": "gzip"})
        assert json_res.status_code == 200
        assert json_res.headers.get("content-encoding") == "gzip"

        dl_res = client.get("/api/v1/reports/t1/download", headers={"Accept-Encoding": "gzip"})
        assert dl_res.status_code == 200
        assert dl_res.headers.get("content-encoding") is None

        range_res = client.get(
            "/api/v1/sample-json",
            headers={"Accept-Encoding": "gzip", "Range": "bytes=0-100"},
        )
        assert range_res.status_code == 200
        assert range_res.headers.get("content-encoding") is None


def test_spa_static_files_sets_cache_headers(tmp_path: Path) -> None:
    static_dir = tmp_path / "static"
    assets_dir = static_dir / "assets"
    assets_dir.mkdir(parents=True)
    (static_dir / "index.html").write_text("<html><body>ok</body></html>", encoding="utf-8")
    (assets_dir / "app-abc123.js").write_text("console.log('ok');", encoding="utf-8")

    app = FastAPI()
    app.mount("/", SPAStaticFiles(directory=str(static_dir), html=True), name="static")

    with TestClient(app) as client:
        index_res = client.get("/")
        assert index_res.status_code == 200
        assert index_res.headers.get("cache-control") == "no-cache"

        spa_res = client.get("/tasks/12345")
        assert spa_res.status_code == 200
        assert spa_res.headers.get("cache-control") == "no-cache"

        asset_res = client.get("/assets/app-abc123.js")
        assert asset_res.status_code == 200
        assert asset_res.headers.get("cache-control") == "public, max-age=31536000, immutable"


def test_auth_disabled_allows_direct_access_and_ignores_stale_tokens(
    tmp_path: Path, monkeypatch
) -> None:
    from app.api.router import api_router
    from app.models.user import User

    engine = create_engine(
        f"sqlite:///{tmp_path / 'auth_free.sqlite'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=engine)
    SessionLocal = sessionmaker(bind=engine)
    db = SessionLocal()
    db.add(
        User(
            username="admin",
            password_hash="not-a-real-hash",
            display_name="管理员",
            role="admin",
            is_active=True,
        )
    )
    db.commit()
    db.close()

    def override_db():
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()

    app = FastAPI()
    app.include_router(api_router)
    app.dependency_overrides[get_db] = override_db

    monkeypatch.setattr(settings, "auth_disabled", False)
    with TestClient(app) as client:
        assert client.get("/api/v1/auth/me").status_code == 401

    monkeypatch.setattr(settings, "auth_disabled", True)
    with TestClient(app) as client:
        me_res = client.get("/api/v1/auth/me")
        assert me_res.status_code == 200
        me = me_res.json()["data"]
        assert me["username"] == "admin"
        assert me["auth_disabled"] is True

        stale_res = client.get(
            "/api/v1/tasks/stats",
            headers={"Authorization": "Bearer expired-or-invalid-token"},
        )
        assert stale_res.status_code == 200

