from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from job_engine.config.settings import load_settings
from job_engine.database.connection import DatabaseConnectionError, DatabaseStatus
from job_engine.main import create_app


class FakeDatabase:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.disposed = False

    def check_connection(self) -> DatabaseStatus:
        if self.error:
            raise self.error
        return DatabaseStatus(database="fake_db", server_version="17.0", latency_ms=1.5)

    def dispose(self) -> None:
        self.disposed = True


@pytest.fixture
def settings(clean_db_env, config_file, tmp_path):
    return load_settings(config_file, env_file=None, project_root=tmp_path)


def test_health_endpoint(settings):
    with TestClient(create_app(settings, database=FakeDatabase())) as client:
        response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["app"] == "Test Engine"
    assert body["version"] == "9.9.9"
    assert body["environment"] == "test"
    assert "timestamp" in body


def test_db_health_ok(settings):
    with TestClient(create_app(settings, database=FakeDatabase())) as client:
        response = client.get("/api/health/db")
    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "database": "connected",
        "database_name": "fake_db",
        "server_version": "17.0",
        "latency_ms": 1.5,
        "detail": None,
    }


def test_db_health_failure_returns_503_without_details(settings):
    db = FakeDatabase(DatabaseConnectionError("Could not connect: password=leak"))
    with TestClient(create_app(settings, database=db)) as client:
        response = client.get("/api/health/db")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error"
    assert body["database"] == "unavailable"
    assert "leak" not in response.text


def test_shutdown_disposes_database(settings):
    db = FakeDatabase()
    with TestClient(create_app(settings, database=db)):
        pass
    assert db.disposed


def test_cors_allows_configured_frontend(settings):
    with TestClient(create_app(settings, database=FakeDatabase())) as client:
        response = client.options(
            "/api/health",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
            },
        )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


def test_cors_rejects_unknown_origin(settings):
    with TestClient(create_app(settings, database=FakeDatabase())) as client:
        response = client.get("/api/health", headers={"Origin": "http://evil.example"})
    assert "access-control-allow-origin" not in response.headers


def test_openapi_served_under_api_prefix(settings):
    with TestClient(create_app(settings, database=FakeDatabase())) as client:
        assert client.get("/api/openapi.json").status_code == 200
