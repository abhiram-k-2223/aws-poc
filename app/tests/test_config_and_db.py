"""Unit tests for runtime configuration, SQL helpers, and the migration runner."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect

from app.config import (
    CONFIG_PARAM_NAMES,
    Settings,
    load_aws_runtime_settings,
    resolve_runtime_settings,
    settings_from_env,
)
from app.db import (
    MIGRATIONS_DIR,
    _apply_migrations,
    init_database,
    split_sql_statements,
)

PARAM_VALUES = {
    "db_host": "ticketdesk.internal",
    "db_port": "5432",
    "db_name": "ticketdesk",
    "db_secret_arn": "arn:aws:secretsmanager:ap-south-1:123456789012:secret:rds!db-placeholder",
    "s3_attachments_bucket": "tkt-ab-attachments-123456789012",
    "aws_region": "ap-south-1",
}
SECRET_PAYLOAD = {"username": "ticketdesk", "password": "unit-test-only"}


class FakeSSM:
    def __init__(self, pages: list[dict] | None = None) -> None:
        self.pages = pages if pages is not None else [self._default_page()]
        self.calls: list[dict] = []

    @staticmethod
    def _default_page() -> dict:
        return {
            "Parameters": [
                {"Name": f"/tkt-ab/config/{name}", "Value": value}
                for name, value in PARAM_VALUES.items()
            ]
        }

    def get_parameters_by_path(self, **kwargs):
        self.calls.append(dict(kwargs))
        if "NextToken" in kwargs:
            return self.pages[1]
        response = dict(self.pages[0])
        if len(self.pages) > 1:
            response["NextToken"] = "page-2"
        return response


class FakeSecrets:
    def __init__(self, secret: dict | None = None) -> None:
        self.secret = SECRET_PAYLOAD if secret is None else secret
        self.calls: list[dict] = []

    def get_secret_value(self, **kwargs):
        self.calls.append(dict(kwargs))
        return {"SecretString": json.dumps(self.secret)}


class FlakySSM:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.attempts = 0

    def get_parameters_by_path(self, **kwargs):
        self.attempts += 1
        if self.attempts <= self.failures:
            raise RuntimeError("configuration not ready")
        return FakeSSM._default_page()


def base_settings() -> Settings:
    return Settings(
        app_config_prefix="/tkt-ab/config",
        aws_region="us-east-1",
        app_version="sha-test",
        serve_static=False,
    )


def test_load_aws_runtime_settings_fetches_ssm_pages_and_secret():
    first_page = {
        "Parameters": [
            {"Name": "/tkt-ab/config/db_host", "Value": PARAM_VALUES["db_host"]},
            {"Name": "/tkt-ab/config/db_port", "Value": "5432"},
            {"Name": "/tkt-ab/config/db_name", "Value": "ticketdesk"},
        ],
        "NextToken": "page-2",
    }
    second_page = {
        "Parameters": [
            {"Name": "/tkt-ab/config/db_secret_arn", "Value": PARAM_VALUES["db_secret_arn"]},
            {"Name": "/tkt-ab/config/s3_attachments_bucket", "Value": PARAM_VALUES["s3_attachments_bucket"]},
            {"Name": "/tkt-ab/config/aws_region", "Value": "ap-south-1"},
        ]
    }
    ssm = FakeSSM([first_page, second_page])
    secrets = FakeSecrets()

    resolved = load_aws_runtime_settings(base_settings(), ssm_client=ssm, secrets_client=secrets)

    assert ssm.calls == [
        {"Path": "/tkt-ab/config", "Recursive": False, "WithDecryption": False},
        {
            "Path": "/tkt-ab/config",
            "Recursive": False,
            "WithDecryption": False,
            "NextToken": "page-2",
        },
    ]
    assert secrets.calls == [{"SecretId": PARAM_VALUES["db_secret_arn"]}]
    assert resolved.db_configured
    url = resolved.database_url
    assert url.drivername == "postgresql+psycopg"
    assert url.username == "ticketdesk"
    assert url.password == "unit-test-only"
    assert url.host == "ticketdesk.internal"
    assert url.port == 5432
    assert url.database == "ticketdesk"
    assert url.query == {"sslmode": "require"}
    assert resolved.s3_attachments_bucket == PARAM_VALUES["s3_attachments_bucket"]
    assert resolved.aws_region == "ap-south-1"
    assert resolved.app_version == "sha-test"
    assert resolved.app_config_prefix == "/tkt-ab/config"
    assert "unit-test-only" not in repr(resolved)


def test_load_aws_runtime_settings_reports_missing_parameters():
    page = {
        "Parameters": [
            {"Name": "/tkt-ab/config/db_host", "Value": "db"},
            {"Name": "/tkt-ab/config/db_port", "Value": "5432"},
        ]
    }
    secrets = FakeSecrets()
    with pytest.raises(RuntimeError) as excinfo:
        load_aws_runtime_settings(
            base_settings(), ssm_client=FakeSSM([page]), secrets_client=secrets
        )
    message = str(excinfo.value)
    assert "Missing SSM parameters" in message
    for name in CONFIG_PARAM_NAMES:
        if name not in {"db_host", "db_port"}:
            assert name in message
    assert secrets.calls == []


def test_load_aws_runtime_settings_rejects_secret_without_credentials():
    with pytest.raises(RuntimeError):
        load_aws_runtime_settings(
            base_settings(), ssm_client=FakeSSM(), secrets_client=FakeSecrets({"username": "u"})
        )


def test_resolve_runtime_settings_retries_with_backoff_then_succeeds():
    now = [0.0]
    sleeps: list[float] = []

    def clock() -> float:
        return now[0]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    ssm = FlakySSM(failures=2)
    resolved = resolve_runtime_settings(
        base_settings(),
        timeout_seconds=10,
        ssm_client=ssm,
        secrets_client=FakeSecrets(),
        sleep=sleep,
        clock=clock,
    )
    assert ssm.attempts == 3
    assert sleeps == [1.0, 2.0]
    assert resolved.db_configured


def test_resolve_runtime_settings_raises_after_timeout():
    now = [0.0]
    sleeps: list[float] = []

    def clock() -> float:
        return now[0]

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    ssm = FlakySSM(failures=99)
    with pytest.raises(RuntimeError, match="configuration not ready"):
        resolve_runtime_settings(
            base_settings(),
            timeout_seconds=3,
            ssm_client=ssm,
            secrets_client=FakeSecrets(),
            sleep=sleep,
            clock=clock,
        )
    assert ssm.attempts == 3
    assert sleeps == [1.0, 2.0]


def test_resolve_runtime_settings_without_prefix_returns_base_untouched():
    ssm = FlakySSM(failures=99)
    settings = Settings(aws_region="us-east-1")
    assert (
        resolve_runtime_settings(
            settings, timeout_seconds=1, ssm_client=ssm, secrets_client=FakeSecrets()
        )
        is settings
    )
    assert ssm.attempts == 0


def test_settings_from_env_local_mode(monkeypatch):
    for name in (
        "APP_CONFIG_PREFIX",
        "DATABASE_URL",
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "DB_USER",
        "DB_PASSWORD",
        "S3_ATTACHMENTS_BUCKET",
        "AWS_REGION",
        "SERVE_STATIC",
        "APP_VERSION",
    ):
        monkeypatch.delenv(name, raising=False)

    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")
    monkeypatch.setenv("S3_ATTACHMENTS_BUCKET", "local-bucket")
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    monkeypatch.setenv("SERVE_STATIC", "true")
    monkeypatch.setenv("APP_VERSION", "dev-local")
    settings = settings_from_env()
    assert settings.database_url == "sqlite+pysqlite:///:memory:"
    assert settings.app_config_prefix is None
    assert settings.s3_attachments_bucket == "local-bucket"
    assert settings.aws_region == "ap-south-1"
    assert settings.serve_static is True
    assert settings.app_version == "dev-local"


def test_settings_from_env_db_parts_and_hidden_repr(monkeypatch):
    for name in (
        "APP_CONFIG_PREFIX",
        "DATABASE_URL",
        "DB_HOST",
        "DB_PORT",
        "DB_NAME",
        "DB_USER",
        "DB_PASSWORD",
        "S3_ATTACHMENTS_BUCKET",
        "AWS_REGION",
        "SERVE_STATIC",
        "APP_VERSION",
    ):
        monkeypatch.delenv(name, raising=False)

    monkeypatch.setenv("DB_HOST", "localhost")
    monkeypatch.setenv("DB_PORT", "5433")
    monkeypatch.setenv("DB_NAME", "ticketdesk")
    monkeypatch.setenv("DB_USER", "ticketdesk")
    monkeypatch.setenv("DB_PASSWORD", "unit-test-only")
    settings = settings_from_env()
    assert settings.db_configured
    assert settings.database_url.host == "localhost"
    assert settings.database_url.port == 5433
    assert settings.database_url.database == "ticketdesk"
    assert settings.database_url.username == "ticketdesk"
    assert settings.database_url.password == "unit-test-only"
    assert settings.database_url.drivername == "postgresql+psycopg"
    assert "unit-test-only" not in repr(settings)
    assert settings.serve_static is False
    assert settings.app_version == "dev"


def test_settings_from_env_prefix_mode_ignores_local_db_env(monkeypatch):
    monkeypatch.setenv("APP_CONFIG_PREFIX", "/tkt-ab/config/")
    monkeypatch.setenv("DATABASE_URL", "sqlite+pysqlite:///:memory:")
    monkeypatch.setenv("DB_HOST", "localhost")
    monkeypatch.setenv("DB_NAME", "ticketdesk")
    monkeypatch.setenv("DB_USER", "ticketdesk")
    monkeypatch.setenv("DB_PASSWORD", "unit-test-only")
    settings = settings_from_env()
    assert settings.app_config_prefix == "/tkt-ab/config"
    assert settings.database_url is None
    assert settings.db_configured is False


def test_split_sql_statements_strips_comments_and_empty_parts():
    sql = """
    -- a leading comment
    CREATE TABLE one (id INT);
    -- another comment
    INSERT INTO one (id) VALUES (1);

    CREATE INDEX ix_one ON one (id)
    """
    assert split_sql_statements(sql) == [
        "CREATE TABLE one (id INT)",
        "INSERT INTO one (id) VALUES (1)",
        "CREATE INDEX ix_one ON one (id)",
    ]


def test_initial_migration_contains_required_schema_contract():
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    assert [path.name for path in files] == ["001_init.sql"]
    sql = files[0].read_text(encoding="utf-8")
    for expected in (
        "CREATE TABLE IF NOT EXISTS tickets",
        "CREATE TABLE IF NOT EXISTS comments",
        "CREATE TABLE IF NOT EXISTS attachments",
        "GENERATED BY DEFAULT AS IDENTITY",
        "CREATE INDEX IF NOT EXISTS ix_tickets_status",
        "CREATE INDEX IF NOT EXISTS ix_tickets_priority",
        "CREATE INDEX IF NOT EXISTS ix_tickets_category",
        "CONSTRAINT uq_attachments_ticket_id UNIQUE (ticket_id)",
        "CONSTRAINT fk_attachments_ticket_id FOREIGN KEY (ticket_id) REFERENCES tickets (id) ON DELETE CASCADE",
        "ck_tickets_status",
        "ck_tickets_priority",
        "ck_tickets_category",
        "'OPEN'",
        "'IN_PROGRESS'",
        "'RESOLVED'",
        "'CLOSED'",
        "'LOW'",
        "'MEDIUM'",
        "'HIGH'",
        "'URGENT'",
        "'HARDWARE'",
        "'SOFTWARE'",
        "'NETWORK'",
        "'ACCESS'",
        "'OTHER'",
        "DEFAULT 'demo-user'",
        "thumbnail_key TEXT",
        "TIMESTAMPTZ",
    ):
        assert expected in sql, f"missing from 001_init.sql: {expected}"
    # The splitter must be able to apply this file.
    statements = split_sql_statements(sql)
    assert len(statements) == 7
    assert all(statement.strip() for statement in statements)


def test_init_database_sqlite_creates_tables_idempotently():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    init_database(engine)
    init_database(engine)
    tables = set(inspect(engine).get_table_names())
    assert {"tickets", "comments", "attachments"} <= tables
    unique_constraints = inspect(engine).get_unique_constraints("attachments")
    assert any(set(item["column_names"]) == {"ticket_id"} for item in unique_constraints)
    engine.dispose()


def test_apply_migrations_is_versioned_and_idempotent(tmp_path: Path):
    engine = create_engine("sqlite+pysqlite:///:memory:")
    (tmp_path / "001_create.sql").write_text(
        "-- comment\nCREATE TABLE alpha (id INTEGER PRIMARY KEY);\n"
        "INSERT INTO alpha (id) VALUES (1);\n",
        encoding="utf-8",
    )
    (tmp_path / "002_more.sql").write_text(
        "CREATE TABLE beta (id INTEGER PRIMARY KEY, alpha_id INTEGER REFERENCES alpha(id) ON DELETE CASCADE);",
        encoding="utf-8",
    )
    files = sorted(tmp_path.glob("*.sql"))

    assert _apply_migrations(engine, files) == ["001_create.sql", "002_more.sql"]
    assert _apply_migrations(engine, files) == []

    with engine.connect() as conn:
        versions = [row[0] for row in conn.exec_driver_sql("SELECT version FROM schema_migrations ORDER BY version")]
        alpha_count = conn.exec_driver_sql("SELECT COUNT(*) FROM alpha").scalar_one()
    assert versions == ["001_create.sql", "002_more.sql"]
    assert alpha_count == 1
    assert {"alpha", "beta", "schema_migrations"} <= set(inspect(engine).get_table_names())
    engine.dispose()
