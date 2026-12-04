"""Shared setup for CLI scripts: import path, settings, logging, exit codes."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend" / "src"))

from job_engine.config.settings import ConfigurationError, Settings, load_settings  # noqa: E402
from job_engine.utils.logger import setup_logging  # noqa: E402

EXIT_OK, EXIT_FAILED, EXIT_CONFIG, EXIT_PARTIAL, EXIT_BUSY = 0, 1, 2, 3, 4


def init(console_level: str | None = None) -> Settings:
    """Load settings and configure logging; exit with code 2 on bad config."""
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"FAILED: configuration error: {exc}", file=sys.stderr)
        sys.exit(EXIT_CONFIG)
    setup_logging(
        level=console_level or settings.logging.level,
        log_dir=settings.log_directory,
        file_name=settings.logging.file_name,
        max_bytes=settings.logging.max_bytes,
        backup_count=settings.logging.backup_count,
    )
    return settings
