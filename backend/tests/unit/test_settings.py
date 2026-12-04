from __future__ import annotations

from pathlib import Path

import pytest

from job_engine.config.settings import DEFAULT_CONFIG_PATH, ConfigurationError, load_settings


def test_loads_yaml_and_env(clean_db_env, config_file, tmp_path):
    clean_db_env.setenv("DB_HOST", "db.local")
    clean_db_env.setenv("DB_PORT", "6543")
    clean_db_env.setenv("DB_NAME", "jobs")
    clean_db_env.setenv("DB_USER", "app")
    clean_db_env.setenv("DB_PASSWORD", "s3cret")

    settings = load_settings(config_file, env_file=None, project_root=tmp_path)

    assert settings.app.name == "Test Engine"
    assert settings.app.environment == "test"
    assert settings.api.cors_origins == ["http://localhost:5173"]
    assert settings.database.pool_size == 2
    assert settings.logging.level == "DEBUG"
    assert settings.log_directory == tmp_path / "logs"

    url = settings.database_url
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database, url.username) == ("db.local", 6543, "jobs", "app")
    assert url.password == "s3cret"


def test_defaults_when_env_missing(clean_db_env, config_file):
    url = load_settings(config_file, env_file=None).database_url
    assert (url.host, url.port, url.database, url.username) == (
        "localhost", 5432, "global_job_engine", "postgres",
    )
    assert url.password is None


def test_reads_env_file(clean_db_env, config_file, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("DB_NAME=from_file\nDB_PASSWORD=pw\n", encoding="utf-8")
    url = load_settings(config_file, env_file=env_file).database_url
    assert url.database == "from_file"
    assert url.password == "pw"


def test_special_characters_in_password_are_escaped(clean_db_env, config_file):
    clean_db_env.setenv("DB_PASSWORD", "p@ss:w/rd#%")
    settings = load_settings(config_file, env_file=None)
    rendered = settings.database_url.render_as_string(hide_password=False)
    assert "p%40ss%3Aw%2Frd%23%25" in rendered
    assert settings.database_url.password == "p@ss:w/rd#%"


def test_database_url_overrides_parts(clean_db_env, config_file):
    clean_db_env.setenv("DB_HOST", "ignored")
    clean_db_env.setenv("DATABASE_URL", "postgres://u:pw@remotehost:5555/otherdb")
    url = load_settings(config_file, env_file=None).database_url
    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database) == ("remotehost", 5555, "otherdb")


def test_blank_database_url_falls_back_to_parts(clean_db_env, config_file):
    clean_db_env.setenv("DATABASE_URL", "   ")
    clean_db_env.setenv("DB_NAME", "partsdb")
    assert load_settings(config_file, env_file=None).database_url.database == "partsdb"


def test_password_never_in_repr_or_safe_url(clean_db_env, config_file):
    clean_db_env.setenv("DB_PASSWORD", "topsecret")
    settings = load_settings(config_file, env_file=None)
    assert "topsecret" not in settings.safe_database_url
    assert "***" in settings.safe_database_url
    assert "topsecret" not in repr(settings)
    assert "topsecret" not in str(settings)


@pytest.mark.parametrize(
    "url",
    ["sqlite:///jobs.db", "mysql://u:p@h/db"],
)
def test_non_postgres_url_rejected(clean_db_env, config_file, url):
    clean_db_env.setenv("DATABASE_URL", url)
    with pytest.raises(ConfigurationError, match="PostgreSQL"):
        load_settings(config_file, env_file=None)


def test_malformed_database_url_rejected(clean_db_env, config_file):
    clean_db_env.setenv("DATABASE_URL", "not a url")
    with pytest.raises(ConfigurationError, match="DATABASE_URL"):
        load_settings(config_file, env_file=None)


def test_database_url_without_db_name_rejected(clean_db_env, config_file):
    clean_db_env.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432")
    with pytest.raises(ConfigurationError, match="database name"):
        load_settings(config_file, env_file=None)


@pytest.mark.parametrize("port", ["0", "70000", "abc"])
def test_invalid_port_rejected(clean_db_env, config_file, port):
    clean_db_env.setenv("DB_PORT", port)
    with pytest.raises(ConfigurationError, match="db_port"):
        load_settings(config_file, env_file=None)


def test_empty_required_value_rejected(clean_db_env, config_file):
    clean_db_env.setenv("DB_HOST", "")
    with pytest.raises(ConfigurationError, match="db_host"):
        load_settings(config_file, env_file=None)


def test_validation_error_does_not_leak_input_values(clean_db_env, config_file):
    clean_db_env.setenv("DB_PORT", "leaky-value")
    with pytest.raises(ConfigurationError) as exc_info:
        load_settings(config_file, env_file=None)
    assert "leaky-value" not in str(exc_info.value)


def test_missing_config_file(clean_db_env, tmp_path):
    with pytest.raises(ConfigurationError, match="not found"):
        load_settings(tmp_path / "missing.yaml", env_file=None)


def test_invalid_yaml(clean_db_env, tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("app: [unclosed\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="not valid YAML"):
        load_settings(bad, env_file=None)


def test_yaml_must_be_mapping(clean_db_env, tmp_path):
    bad = tmp_path / "list.yaml"
    bad.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="mapping"):
        load_settings(bad, env_file=None)


def test_missing_required_section(clean_db_env, tmp_path):
    bad = tmp_path / "noapp.yaml"
    bad.write_text("api:\n  prefix: /api\n", encoding="utf-8")
    with pytest.raises(ConfigurationError, match="app"):
        load_settings(bad, env_file=None)


@pytest.mark.parametrize(
    ("snippet", "field"),
    [
        ("app: {name: X, version: '1', environment: staging}", "app.environment"),
        ("app: {name: X, version: '1'}\nlogging: {level: LOUD}", "logging.level"),
        ("app: {name: X, version: '1'}\ndatabase: {pool_size: 0}", "database.pool_size"),
        ("app: {name: X, version: '1'}\napi: {prefix: api}", "api.prefix"),
    ],
)
def test_invalid_yaml_values(clean_db_env, tmp_path, snippet, field):
    bad = tmp_path / "bad.yaml"
    bad.write_text(snippet, encoding="utf-8")
    with pytest.raises(ConfigurationError, match=field.replace(".", r"\.")):
        load_settings(bad, env_file=None)


def test_project_settings_file_is_valid(clean_db_env):
    """The committed config/settings.yaml must always load."""
    settings = load_settings(DEFAULT_CONFIG_PATH, env_file=None)
    assert settings.api.prefix == "/api"
    assert Path(settings.project_root, "config", "settings.yaml").is_file()
