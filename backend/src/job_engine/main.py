"""FastAPI application entry point.

Run from the project root:
    uvicorn job_engine.main:app --app-dir backend/src --reload
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from job_engine.api import api_router
from job_engine.config.settings import Settings, get_settings
from job_engine.database.connection import Database
from job_engine.http_client import HttpClient
from job_engine.services.career_crawl import CareerCrawlService
from job_engine.services.collection import CollectionService
from job_engine.services.company_discovery import CompanyDiscoveryService
from job_engine.services.matching import MatchingService
from job_engine.services.search_discovery import SearchDiscoveryService
from job_engine.utils.logger import setup_logging

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, database: Database | None = None) -> FastAPI:
    """Build the application. Configuration is validated here, before startup."""
    settings = settings or get_settings()
    log_file = setup_logging(
        level=settings.logging.level,
        log_dir=settings.log_directory,
        file_name=settings.logging.file_name,
        max_bytes=settings.logging.max_bytes,
        backup_count=settings.logging.backup_count,
    )
    db = database or Database(settings)
    http = HttpClient(settings.http)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting %s v%s (%s); database=%s; log file=%s",
            settings.app.name,
            settings.app.version,
            settings.app.environment,
            settings.safe_database_url,
            log_file,
        )
        yield
        http.close()
        db.dispose()
        logger.info("Shutdown complete")

    app = FastAPI(
        title=settings.app.name,
        version=settings.app.version,
        debug=settings.app.debug,
        lifespan=lifespan,
        docs_url=f"{settings.api.prefix}/docs",
        redoc_url=None,
        openapi_url=f"{settings.api.prefix}/openapi.json",
    )
    app.state.settings = settings
    app.state.db = db
    app.state.http = http
    app.state.collection = CollectionService(db, http, settings)
    app.state.discovery = CompanyDiscoveryService(db, http, settings)
    app.state.search = SearchDiscoveryService(db, settings)
    app.state.crawler = CareerCrawlService(db, settings)
    app.state.matching = MatchingService(db, settings)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.api.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(api_router, prefix=settings.api.prefix)
    return app


app = create_app()
