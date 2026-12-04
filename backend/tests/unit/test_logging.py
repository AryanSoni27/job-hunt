from __future__ import annotations

import logging

import pytest

from job_engine.utils.logger import redact, setup_logging


@pytest.fixture
def restore_root_logger():
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in list(root.handlers):
        if handler not in handlers:
            root.removeHandler(handler)
            handler.close()
    root.setLevel(level)


def _flush():
    for handler in logging.getLogger().handlers:
        handler.flush()


def test_writes_formatted_records_to_rotating_file(tmp_path, restore_root_logger):
    log_file = setup_logging(level="INFO", log_dir=tmp_path / "logs", file_name="t.log")
    logging.getLogger("job_engine.test").info("hello world")
    logging.getLogger("job_engine.test").debug("hidden")
    _flush()

    content = log_file.read_text(encoding="utf-8")
    assert "| INFO     | job_engine.test | hello world" in content
    assert "hidden" not in content
    # timestamp prefix: YYYY-MM-DD HH:MM:SS
    assert content[4] == "-" and content[13] == ":"


def test_setup_is_idempotent(tmp_path, restore_root_logger):
    setup_logging(log_dir=tmp_path)
    setup_logging(log_dir=tmp_path)
    ours = [h for h in logging.getLogger().handlers if getattr(h, "_job_engine_handler", False)]
    assert len(ours) == 2  # one console + one file


def test_secrets_are_redacted_in_log_file(tmp_path, restore_root_logger):
    log_file = setup_logging(log_dir=tmp_path)
    log = logging.getLogger("job_engine.test")
    log.error("url=%s", "postgresql+psycopg://app:hunter2@localhost/db")
    log.error("password=hunter2 token: abc123")
    _flush()
    content = log_file.read_text(encoding="utf-8")
    assert "hunter2" not in content
    assert "abc123" not in content
    assert "postgresql+psycopg://app:***@localhost/db" in content


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("postgresql://u:p%40ss@h:5432/d", "postgresql://u:***@h:5432/d"),
        ("PASSWORD = 'x y'", "PASSWORD = ***"),
        ("api_key=abc&x=1", "api_key=***&x=1"),
        ("nothing secret here", "nothing secret here"),
    ],
)
def test_redact(raw, expected):
    assert redact(raw) == expected
