"""Runtime configuration for the TicketDesk API.

Two modes are supported:
- Local/no-DB mode: values come from standard environment variables.
- AWS mode (`APP_CONFIG_PREFIX` set): configuration is fetched at startup from
  SSM Parameter Store and the RDS-managed Secrets Manager secret using the
  ECS task role's default credential chain.
"""

from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from sqlalchemy.engine import URL

logger = logging.getLogger(__name__)

STARTUP_TIMEOUT_SECONDS = 120.0
DEFAULT_FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
CONFIG_PARAM_NAMES = (
    "db_host",
    "db_port",
    "db_name",
    "db_secret_arn",
    "s3_attachments_bucket",
    "aws_region",
)


@dataclass
class Settings:
    database_url: str | URL | None = field(default=None, repr=False)
    s3_attachments_bucket: str | None = None
    aws_region: str = "us-east-1"
    serve_static: bool = False
    app_version: str = "dev"
    app_config_prefix: str | None = None
    frontend_dir: Path = DEFAULT_FRONTEND_DIR

    @property
    def db_configured(self) -> bool:
        return self.database_url is not None


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def settings_from_env() -> Settings:
    """Read configuration from environment variables without calling AWS."""
    prefix = (os.getenv("APP_CONFIG_PREFIX") or "").strip().strip("/")
    settings = Settings(
        s3_attachments_bucket=os.getenv("S3_ATTACHMENTS_BUCKET") or None,
        aws_region=os.getenv("AWS_REGION") or "us-east-1",
        serve_static=env_bool("SERVE_STATIC"),
        app_version=os.getenv("APP_VERSION") or "dev",
        app_config_prefix=f"/{prefix}" if prefix else None,
        frontend_dir=Path(os.getenv("FRONTEND_DIR") or DEFAULT_FRONTEND_DIR),
    )
    if settings.app_config_prefix:
        return settings

    database_url: str | URL | None = os.getenv("DATABASE_URL") or None
    if database_url is None:
        host = os.getenv("DB_HOST")
        name = os.getenv("DB_NAME")
        user = os.getenv("DB_USER")
        password = os.getenv("DB_PASSWORD")
        if host and name and user and password:
            database_url = URL.create(
                drivername="postgresql+psycopg",
                username=user,
                password=password,
                host=host,
                port=int(os.getenv("DB_PORT") or "5432"),
                database=name,
            )
    settings.database_url = database_url
    return settings


def load_aws_runtime_settings(
    base: Settings,
    *,
    ssm_client: Any | None = None,
    secrets_client: Any | None = None,
) -> Settings:
    """Fetch SSM parameters and the RDS secret once, then build Settings."""
    if not base.app_config_prefix:
        return base

    prefix = "/" + base.app_config_prefix.strip("/")
    ssm = ssm_client or _boto3_client("ssm", base.aws_region)
    params: dict[str, str] = {}
    request_kwargs: dict[str, Any] = {
        "Path": prefix,
        "Recursive": False,
        "WithDecryption": False,
    }
    while True:
        response = ssm.get_parameters_by_path(**request_kwargs)
        for parameter in response.get("Parameters", []):
            name = parameter["Name"].rsplit("/", 1)[-1]
            params[name] = parameter["Value"]
        token = response.get("NextToken")
        if not token:
            break
        request_kwargs["NextToken"] = token

    missing = [name for name in CONFIG_PARAM_NAMES if name not in params]
    if missing:
        raise RuntimeError(
            f"Missing SSM parameters under {prefix}: {', '.join(missing)}"
        )

    secrets = secrets_client or _boto3_client("secretsmanager", base.aws_region)
    secret_response = secrets.get_secret_value(SecretId=params["db_secret_arn"])
    secret_string = secret_response.get("SecretString")
    if not secret_string:
        raise RuntimeError("RDS-managed secret does not contain SecretString")
    secret = json.loads(secret_string)
    username = secret.get("username")
    password = secret.get("password")
    if not username or not password:
        raise RuntimeError("RDS-managed secret is missing username or password")

    database_url = URL.create(
        drivername="postgresql+psycopg",
        username=username,
        password=password,
        host=params["db_host"],
        port=int(params["db_port"]),
        database=params["db_name"],
        query={"sslmode": "require"},
    )
    return Settings(
        database_url=database_url,
        s3_attachments_bucket=params["s3_attachments_bucket"],
        aws_region=params["aws_region"] or base.aws_region,
        serve_static=base.serve_static,
        app_version=base.app_version,
        app_config_prefix=prefix,
        frontend_dir=base.frontend_dir,
    )


def resolve_runtime_settings(
    base: Settings,
    *,
    timeout_seconds: float = STARTUP_TIMEOUT_SECONDS,
    ssm_client: Any | None = None,
    secrets_client: Any | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Settings:
    """Fetch AWS runtime configuration with exponential backoff."""
    if not base.app_config_prefix:
        return base

    deadline = clock() + timeout_seconds
    delay = 1.0
    while True:
        try:
            return load_aws_runtime_settings(
                base, ssm_client=ssm_client, secrets_client=secrets_client
            )
        except Exception as exc:  # noqa: BLE001 - retry any startup/config failure
            remaining = deadline - clock()
            if remaining <= 0:
                raise
            wait_for = min(delay, remaining)
            # Log only the exception type: messages can contain resource identifiers.
            logger.warning(
                "AWS runtime configuration not ready (%s); retrying in %.1fs",
                type(exc).__name__,
                wait_for,
            )
            sleep(wait_for)
            delay = min(delay * 2, 10.0)


def _boto3_client(service_name: str, region: str) -> Any:
    import boto3

    return boto3.client(service_name, region_name=region)
