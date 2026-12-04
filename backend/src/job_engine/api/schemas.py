"""Pydantic response schemas for the REST API."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    status: Literal["ok"]
    app: str
    version: str
    environment: str
    timestamp: datetime


class DatabaseHealthResponse(BaseModel):
    status: Literal["ok", "error"]
    database: Literal["connected", "unavailable"]
    database_name: str | None = None
    server_version: str | None = None
    latency_ms: float | None = None
    detail: str | None = None
