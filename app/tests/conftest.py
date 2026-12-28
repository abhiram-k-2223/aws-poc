"""Shared pytest fixtures. No real AWS or PostgreSQL server is required."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

TEST_BUCKET = "test-attachments"


class FakeS3:
    """Small in-memory stand-in for the boto3 S3 client methods the API uses."""

    def __init__(self) -> None:
        self.presign_calls: list[dict[str, Any]] = []
        self.head_calls: list[dict[str, str]] = []
        self.delete_calls: list[dict[str, str]] = []
        self.existing_objects: set[str] = set()
        self.fail_delete = False

    def generate_presigned_url(
        self,
        ClientMethod: str,
        Params: dict[str, Any] | None = None,
        ExpiresIn: int = 3600,
        HttpMethod: str | None = None,
    ) -> str:
        params = dict(Params or {})
        self.presign_calls.append(
            {
                "ClientMethod": ClientMethod,
                "Params": params,
                "ExpiresIn": ExpiresIn,
                "HttpMethod": HttpMethod,
            }
        )
        method = HttpMethod or ("PUT" if ClientMethod == "put_object" else "GET")
        bucket = params.get("Bucket", "")
        key = quote(str(params.get("Key", "")), safe="/")
        return (
            f"https://{bucket}.s3.amazonaws.com/{key}"
            f"?X-Amz-Signature=fake-{len(self.presign_calls)}"
            f"&X-Amz-Expires={ExpiresIn}&X-Amz-Method={method}"
        )

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.head_calls.append({"Bucket": Bucket, "Key": Key})
        if Key in self.existing_objects:
            return {"ContentLength": 128, "ContentType": "image/jpeg"}
        raise ClientError(
            {"Error": {"Code": "404", "Message": "Not Found"}}, "HeadObject"
        )

    def delete_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        self.delete_calls.append({"Bucket": Bucket, "Key": Key})
        if self.fail_delete:
            raise RuntimeError("simulated S3 delete failure")
        self.existing_objects.discard(Key)
        return {}


@pytest.fixture
def fake_s3() -> FakeS3:
    return FakeS3()


@pytest.fixture
def db_settings() -> Settings:
    return Settings(
        database_url="sqlite+pysqlite:///:memory:",
        s3_attachments_bucket=TEST_BUCKET,
        aws_region="us-east-1",
        app_version="test-sha",
    )


@pytest.fixture
def client(db_settings: Settings, fake_s3: FakeS3):
    app = create_app(settings=db_settings, s3_client=fake_s3, startup_timeout_seconds=5)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def no_db_client(fake_s3: FakeS3):
    settings = Settings(
        database_url=None,
        s3_attachments_bucket=TEST_BUCKET,
        aws_region="us-east-1",
        app_version="test-sha",
    )
    app = create_app(settings=settings, s3_client=fake_s3, startup_timeout_seconds=5)
    with TestClient(app) as test_client:
        yield test_client
