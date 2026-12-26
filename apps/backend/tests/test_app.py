import os
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mato_loop_backend.app import _mount_documentation, _static_headers, _static_path, app
from mato_loop_backend.settings import GeneralSettings, SettingsStore


def test_browser_latency_logging_under_default_uvicorn_configuration() -> None:
    result = subprocess.run(
        [sys.executable, "-c", """
import logging.config
from uuid import UUID
from uvicorn.config import LOGGING_CONFIG
logging.config.dictConfig(LOGGING_CONFIG)
import mato_loop_backend.app
logging.getLogger('httpx').info('private-request-url')
from mato_loop_backend.execution.browsers import _browser_latency
with _browser_latency('snapshot', UUID(int=1)):
    pass
"""],
        env={**os.environ, "MATO_LOOP_LOG_LEVEL": "INFO"},
        capture_output=True, text=True, check=True, timeout=30,
    )
    assert "Browser coordinator latency operation=snapshot" in result.stderr
    assert "outcome=ok" in result.stderr and "total_ms" in result.stderr
    assert "private-request-url" not in result.stderr


def test_liveness() -> None:
    # Exercise routes without background services; test_harness_restart_contract covers lifespan.
    with closing(TestClient(app)) as client:
        response = client.get("/api/health/live")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_agent_installer_is_publicly_available() -> None:
    with closing(TestClient(app)) as client:
        response = client.get("/api/execution-agents/install.sh")
        windows = client.get("/api/execution-agents/setup.ps1")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/x-shellscript")
    assert response.headers["cache-control"] == "no-cache"
    assert response.text.startswith("#!/usr/bin/env sh\n")
    assert "matoloop-agent install|adopt|update|status|uninstall" in windows.text


def test_setup_pipe_keeps_the_terminal_for_the_menu(monkeypatch, tmp_path: Path) -> None:
    settings = GeneralSettings(publicBaseUrl="https://mato.example")
    monkeypatch.setattr(SettingsStore, "load", AsyncMock(return_value=settings))
    with closing(TestClient(app)) as client:
        shell = client.get("/install.sh")
        windows = client.get("/install.ps1")
        installer = client.get("/api/execution-agents/install.sh")
    assert shell.status_code == windows.status_code == 200
    assert "$url = 'https://mato.example'" in windows.text
    assert '"$url/api/execution-agents/setup.ps1"' in windows.text

    # Serve the real setup locally; only the menu should consume the terminal input.
    (tmp_path / "bootstrap").write_bytes(shell.content)
    (tmp_path / "setup").write_bytes(installer.content)
    curl = tmp_path / "curl"
    curl.write_text(
        '#!/bin/sh\n[ "$3" = https://mato.example/api/execution-agents/install.sh ] || exit 1\n'
        'cp setup "$5"\n'
    )
    curl.chmod(0o700)
    result = subprocess.run(
        ["script", "-qec", "cat bootstrap | sh", "/dev/null"],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"},
        input="2\n", text=True, capture_output=True, timeout=10, check=True,
    )
    assert "2) Installation details" in result.stdout


def test_validation_errors_use_stable_codes() -> None:
    with closing(TestClient(app)) as client:
        response = client.post(
            "/api/auth/setup",
            json={"username": "test", "password": "too-short"},
        )

    assert response.status_code == 422
    assert response.json() == {
        "error": {
            "code": "validation.tooShort",
            "message": "The request contains invalid data.",
            "field": "password",
            "params": {"minLength": 10},
        }
    }


def test_domain_errors_use_stable_codes() -> None:
    with closing(TestClient(app)) as client:
        response = client.get("/api/sessions")

    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "auth.notAuthenticated",
            "message": "Authentication failed.",
        }
    }


def test_attachment_download_requires_authentication() -> None:
    with closing(TestClient(app)) as client:
        response = client.get(
            f"/api/sessions/{uuid4()}/messages/{uuid4()}/attachments/{uuid4()}"
        )

    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "code": "auth.notAuthenticated",
            "message": "Authentication failed.",
        }
    }


def test_workspace_file_update_requires_authentication() -> None:
    with closing(TestClient(app)) as client:
        response = client.put(
            "/api/workspace/files",
            json={
                "path": "notes.txt",
                "content": "new",
                "expected_revision": "0" * 64,
            },
        )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "auth.notAuthenticated"


def test_workspace_usage_requires_authentication() -> None:
    with closing(TestClient(app)) as client:
        response = client.get("/api/workspace/usage", params={"session_id": uuid4()})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "auth.notAuthenticated"


def test_notifications_require_authentication() -> None:
    with closing(TestClient(app)) as client:
        response = client.get("/api/notifications")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "auth.notAuthenticated"


def test_web_push_config_requires_authentication() -> None:
    with closing(TestClient(app)) as client:
        response = client.get("/api/notifications/push/config")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "auth.notAuthenticated"


def test_general_attachment_routes_are_registered() -> None:
    paths = app.openapi()["paths"]

    assert "/api/sessions/with-attachments" in paths
    assert "/api/sessions/{session_id}/messages/with-attachments" in paths


def test_static_paths_cannot_escape_static_root(tmp_path: Path) -> None:
    static_root = tmp_path / "static"
    static_root.mkdir()

    assert _static_path(static_root, "assets/app.js") == static_root / "assets/app.js"
    assert _static_path(static_root, "../secret.txt") is None


def test_pwa_entry_files_are_not_cached() -> None:
    assert _static_headers("sw.js") == {
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Service-Worker-Allowed": "/",
    }
    assert _static_headers("manifest.webmanifest")["Cache-Control"] == (
        "no-cache, no-store, must-revalidate"
    )
    assert _static_headers("assets/app.js") == {}


def test_documentation_serves_public_directory_urls(tmp_path: Path) -> None:
    docs_dir = tmp_path / "docs"
    guide_dir = docs_dir / "guide"
    guide_dir.mkdir(parents=True)
    (docs_dir / "index.html").write_text("Documentation", encoding="utf-8")
    (guide_dir / "index.html").write_text("Guide", encoding="utf-8")

    documentation_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    _mount_documentation(documentation_app, docs_dir)

    @documentation_app.get("/{full_path:path}")
    async def spa_fallback(full_path: str) -> str:
        return f"SPA: {full_path}"

    with TestClient(documentation_app) as client:
        redirect = client.get("/docs")
        index = client.get("/docs/")
        guide = client.get("/docs/guide/")
        missing = client.get("/docs/missing/")

    assert [response.status_code for response in redirect.history] == [308]
    assert redirect.history[0].headers["location"] == "/docs/"
    assert redirect.text == "Documentation"
    assert index.status_code == 200
    assert index.text == "Documentation"
    assert guide.status_code == 200
    assert guide.text == "Guide"
    assert missing.status_code == 404
    assert "SPA" not in missing.text
