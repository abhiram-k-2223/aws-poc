"""API contract tests for TicketDesk, using an in-memory SQLite DB and fake S3."""

from __future__ import annotations

import re
import time
from datetime import datetime

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app, sanitize_filename
from app.tests.conftest import TEST_BUCKET, FakeS3

VALID_TICKET = {
    "title": "Laptop will not boot",
    "description": "Shows a black screen after sign-in.",
    "category": "HARDWARE",
    "priority": "MEDIUM",
}
ALL_STATUSES = ["OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED"]
ALL_PRIORITIES = ["LOW", "MEDIUM", "HIGH", "URGENT"]
ALL_CATEGORIES = ["HARDWARE", "SOFTWARE", "NETWORK", "ACCESS", "OTHER"]
UUID_RE = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def make_ticket(client: TestClient, **overrides) -> dict:
    payload = {**VALID_TICKET, **overrides}
    response = client.post("/api/tickets", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def advance(client: TestClient, ticket_id: int, *statuses: str) -> dict:
    body: dict = {}
    for status in statuses:
        response = client.patch(f"/api/tickets/{ticket_id}/status", json={"status": status})
        assert response.status_code == 200, response.text
        body = response.json()
    return body


# ---------- Root and health ----------


def test_root_and_health_with_database(client: TestClient):
    root = client.get("/")
    assert root.status_code == 200
    assert root.json() == {"service": "ticketdesk-api", "status": "ok", "version": "test-sha"}

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "database": "ok"}


def test_root_and_health_without_database(no_db_client: TestClient):
    root = no_db_client.get("/")
    assert root.status_code == 200
    assert root.json() == {"service": "ticketdesk-api", "status": "ok", "version": "test-sha"}

    health = no_db_client.get("/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "database": "not_configured"}

    api_calls = [
        ("get", "/api/tickets", None),
        ("post", "/api/tickets", VALID_TICKET),
        ("get", "/api/tickets/1", None),
        ("patch", "/api/tickets/1/status", {"status": "IN_PROGRESS"}),
        ("get", "/api/tickets/1/comments", None),
        ("post", "/api/tickets/1/comments", {"body": "hello"}),
        ("post", "/api/tickets/1/attachment/presign", {"filename": "a.png", "content_type": "image/png"}),
        ("get", "/api/dashboard/counts", None),
    ]
    for method, path, payload in api_calls:
        response = getattr(no_db_client, method)(path, **({"json": payload} if payload else {}))
        assert response.status_code == 503, f"{method.upper()} {path}: {response.text}"
        assert response.json() == {"detail": "database not configured"}


def test_health_returns_503_when_database_check_fails(client: TestClient):
    class BrokenEngine:
        def connect(self):
            raise RuntimeError("database unreachable")

    original_engine = client.app.state.engine
    client.app.state.engine = BrokenEngine()
    try:
        response = client.get("/health")
    finally:
        client.app.state.engine = original_engine

    assert response.status_code == 503
    assert response.json() == {"status": "unhealthy", "database": "unavailable"}


# ---------- Create ticket ----------


def test_create_ticket_returns_open_ticket_and_strips_text(client: TestClient):
    response = client.post(
        "/api/tickets",
        json={
            "title": "  VPN drops every minute  ",
            "description": "  Started after the client update.  ",
            "category": "NETWORK",
            "priority": "HIGH",
            "status": "CLOSED",
        },
    )
    assert response.status_code == 201, response.text
    ticket = response.json()
    assert isinstance(ticket["id"], int)
    assert ticket["title"] == "VPN drops every minute"
    assert ticket["description"] == "Started after the client update."
    assert ticket["category"] == "NETWORK"
    assert ticket["priority"] == "HIGH"
    assert ticket["status"] == "OPEN"
    assert parse_ts(ticket["created_at"]) == parse_ts(ticket["updated_at"])
    assert "Z" in ticket["created_at"] or "+00:00" in ticket["created_at"]


def test_create_ticket_accepts_200_char_title(client: TestClient):
    title = "x" * 200
    ticket = make_ticket(client, title=title)
    assert ticket["title"] == title


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"description": "d", "category": "HARDWARE", "priority": "LOW"},
        {"title": "", "description": "d", "category": "HARDWARE", "priority": "LOW"},
        {"title": "   ", "description": "d", "category": "HARDWARE", "priority": "LOW"},
        {"title": "x" * 201, "description": "d", "category": "HARDWARE", "priority": "LOW"},
        {"title": "t", "category": "HARDWARE", "priority": "LOW"},
        {"title": "t", "description": "", "category": "HARDWARE", "priority": "LOW"},
        {"title": "t", "description": "   ", "category": "HARDWARE", "priority": "LOW"},
        {"title": "t", "description": "d", "category": "PRINTER", "priority": "LOW"},
        {"title": "t", "description": "d", "category": "hardware", "priority": "LOW"},
        {"title": "t", "description": "d", "category": "HARDWARE", "priority": "CRITICAL"},
        {"title": "t", "description": "d", "category": "HARDWARE", "priority": "high"},
        {"title": "t", "description": "d", "category": "HARDWARE"},
    ],
)
def test_create_ticket_validation_errors(client: TestClient, payload: dict):
    response = client.post("/api/tickets", json=payload)
    assert response.status_code == 400, response.text
    body = response.json()
    assert isinstance(body.get("detail"), str) and body["detail"]
    assert client.get("/api/tickets").json() == []


# ---------- List and filters ----------


def test_list_tickets_orders_newest_first_and_filters_with_and(client: TestClient):
    first = make_ticket(client, title="First", category="HARDWARE", priority="LOW")
    second = make_ticket(client, title="Second", category="SOFTWARE", priority="HIGH")
    third = make_ticket(client, title="Third", category="SOFTWARE", priority="HIGH")
    fourth = make_ticket(client, title="Fourth", category="NETWORK", priority="URGENT")

    def titles(query: str = "") -> list[str]:
        response = client.get(f"/api/tickets{query}")
        assert response.status_code == 200, response.text
        return [item["title"] for item in response.json()]

    assert titles() == ["Fourth", "Third", "Second", "First"]
    assert titles("?priority=HIGH") == ["Third", "Second"]
    assert titles("?category=SOFTWARE") == ["Third", "Second"]
    assert titles("?priority=HIGH&category=SOFTWARE") == ["Third", "Second"]
    assert titles("?priority=HIGH&category=SOFTWARE&status=OPEN") == ["Third", "Second"]
    assert titles("?priority=LOW&category=SOFTWARE") == []
    assert titles(f"?priority=URGENT&category=NETWORK&status=OPEN") == ["Fourth"]

    advance(client, second["id"], "IN_PROGRESS")
    assert titles("?status=OPEN") == ["Fourth", "Third", "First"]
    assert titles("?status=IN_PROGRESS") == ["Second"]
    assert titles("?status=IN_PROGRESS&priority=HIGH&category=SOFTWARE") == ["Second"]
    assert titles("?status=IN_PROGRESS&priority=LOW") == []


@pytest.mark.parametrize(
    "query",
    [
        "?status=open",
        "?status=DONE",
        "?priority=CRITICAL",
        "?priority=high",
        "?category=PRINTER",
        "?category=hardware",
        "?status=OPEN&priority=CRITICAL",
    ],
)
def test_list_tickets_rejects_invalid_filters(client: TestClient, query: str):
    make_ticket(client)
    response = client.get(f"/api/tickets{query}")
    assert response.status_code == 400, response.text
    assert isinstance(response.json().get("detail"), str)


def test_get_missing_ticket_returns_404(client: TestClient):
    response = client.get("/api/tickets/99999")
    assert response.status_code == 404
    assert response.json() == {"detail": "ticket not found"}


# ---------- Status transitions ----------


def test_status_flow_is_forward_only_one_step_at_a_time(client: TestClient):
    ticket = make_ticket(client)
    ticket_id = ticket["id"]

    def transition(status: str):
        return client.patch(f"/api/tickets/{ticket_id}/status", json={"status": status})

    for invalid_initial in ("RESOLVED", "CLOSED", "OPEN"):
        response = transition(invalid_initial)
        assert response.status_code == 409, f"{invalid_initial}: {response.text}"
        assert "invalid status transition" in response.json()["detail"]
    assert transition("DONE").status_code == 400
    assert transition("").status_code == 400
    assert client.patch(f"/api/tickets/{ticket_id}/status", json={}).status_code == 400
    assert client.get(f"/api/tickets/{ticket_id}").json()["status"] == "OPEN"

    time.sleep(0.02)
    in_progress = transition("IN_PROGRESS")
    assert in_progress.status_code == 200
    assert in_progress.json()["status"] == "IN_PROGRESS"
    assert parse_ts(in_progress.json()["updated_at"]) > parse_ts(ticket["updated_at"])

    for invalid in ("OPEN", "CLOSED", "IN_PROGRESS"):
        response = transition(invalid)
        assert response.status_code == 409, f"{invalid}: {response.text}"
        assert "invalid status transition" in response.json()["detail"]
    assert client.get(f"/api/tickets/{ticket_id}").json()["status"] == "IN_PROGRESS"

    resolved = transition("RESOLVED")
    assert resolved.status_code == 200
    assert resolved.json()["status"] == "RESOLVED"
    for invalid in ("OPEN", "IN_PROGRESS", "RESOLVED"):
        assert transition(invalid).status_code == 409

    closed = transition("CLOSED")
    assert closed.status_code == 200
    assert closed.json()["status"] == "CLOSED"
    for invalid in ALL_STATUSES:
        assert transition(invalid).status_code == 409

    detail = client.get(f"/api/tickets/{ticket_id}").json()
    assert detail["status"] == "CLOSED"


def test_status_update_on_missing_ticket_returns_404(client: TestClient):
    response = client.patch("/api/tickets/12345/status", json={"status": "IN_PROGRESS"})
    assert response.status_code == 404
    assert response.json() == {"detail": "ticket not found"}


# ---------- Comments ----------


def test_comments_create_list_and_ticket_detail(client: TestClient):
    ticket = make_ticket(client)
    ticket_id = ticket["id"]

    empty = client.get(f"/api/tickets/{ticket_id}/comments")
    assert empty.status_code == 200
    assert empty.json() == []

    created = client.post(
        f"/api/tickets/{ticket_id}/comments",
        json={"body": "  Investigating BIOS settings.  "},
    )
    assert created.status_code == 201, created.text
    first = created.json()
    assert first["ticket_id"] == ticket_id
    assert first["body"] == "Investigating BIOS settings."
    assert first["author"] == "demo-user"
    assert isinstance(first["id"], int)

    second_response = client.post(
        f"/api/tickets/{ticket_id}/comments",
        json={"body": "Second update", "author": "someone-else"},
    )
    assert second_response.status_code == 201
    second = second_response.json()
    assert second["author"] == "demo-user"

    listed = client.get(f"/api/tickets/{ticket_id}/comments")
    assert listed.status_code == 200
    assert [c["id"] for c in listed.json()] == [first["id"], second["id"]]
    assert [c["body"] for c in listed.json()] == ["Investigating BIOS settings.", "Second update"]

    detail = client.get(f"/api/tickets/{ticket_id}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert [c["id"] for c in detail_body["comments"]] == [first["id"], second["id"]]
    assert detail_body["attachment"] is None

    max_length = client.post(
        f"/api/tickets/{ticket_id}/comments", json={"body": "a" * 2000}
    )
    assert max_length.status_code == 201


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"body": ""},
        {"body": "   "},
        {"body": "a" * 2001},
        {"body": 123},
    ],
)
def test_comment_validation_errors(client: TestClient, payload: dict):
    ticket = make_ticket(client)
    response = client.post(f"/api/tickets/{ticket['id']}/comments", json=payload)
    assert response.status_code == 400, response.text
    assert isinstance(response.json().get("detail"), str)
    assert client.get(f"/api/tickets/{ticket['id']}/comments").json() == []


def test_comments_on_missing_ticket_return_404(client: TestClient):
    assert client.get("/api/tickets/99999/comments").status_code == 404
    response = client.post("/api/tickets/99999/comments", json={"body": "hello"})
    assert response.status_code == 404
    assert response.json() == {"detail": "ticket not found"}


# ---------- Dashboard ----------


def test_dashboard_counts_include_all_keys_and_zeros(client: TestClient):
    initial = client.get("/api/dashboard/counts")
    assert initial.status_code == 200
    assert initial.json() == {
        "by_status": {key: 0 for key in ALL_STATUSES},
        "by_priority": {key: 0 for key in ALL_PRIORITIES},
    }

    low = make_ticket(client, title="Low open", priority="LOW")
    medium = make_ticket(client, title="Medium resolved", priority="MEDIUM")
    high_a = make_ticket(client, title="High closed", priority="HIGH")
    high_b = make_ticket(client, title="High open", priority="HIGH")
    urgent = make_ticket(client, title="Urgent open", priority="URGENT")

    advance(client, low["id"], "IN_PROGRESS")
    advance(client, medium["id"], "IN_PROGRESS", "RESOLVED")
    advance(client, high_a["id"], "IN_PROGRESS", "RESOLVED", "CLOSED")

    counts = client.get("/api/dashboard/counts")
    assert counts.status_code == 200
    body = counts.json()
    assert body == {
        "by_status": {
            "OPEN": 2,
            "IN_PROGRESS": 1,
            "RESOLVED": 1,
            "CLOSED": 1,
        },
        "by_priority": {
            "LOW": 1,
            "MEDIUM": 1,
            "HIGH": 2,
            "URGENT": 1,
        },
    }
    assert list(body["by_status"].keys()) == ALL_STATUSES
    assert list(body["by_priority"].keys()) == ALL_PRIORITIES
    assert high_b["id"] != urgent["id"]


# ---------- Attachment presign ----------


def test_presign_image_metadata_download_and_thumbnail_lookup(client: TestClient, fake_s3: FakeS3):
    ticket = make_ticket(client)
    ticket_id = ticket["id"]

    presign = client.post(
        f"/api/tickets/{ticket_id}/attachment/presign",
        json={"filename": "C:\\Users\\me\\screen shot (1).png", "content_type": "image/png"},
    )
    assert presign.status_code == 200, presign.text
    body = presign.json()
    match = re.fullmatch(rf"attachments/{ticket_id}/({UUID_RE})/screenshot1\.png", body["key"])
    assert match, body["key"]
    attachment_uuid = match.group(1)
    assert body["method"] == "PUT"
    assert body["headers"] == {"Content-Type": "image/png"}
    assert body["upload_url"].startswith(f"https://{TEST_BUCKET}.s3.amazonaws.com/")
    assert f"X-Amz-Expires=300" in body["upload_url"]
    assert len(fake_s3.presign_calls) == 1
    put_call = fake_s3.presign_calls[0]
    assert put_call == {
        "ClientMethod": "put_object",
        "Params": {
            "Bucket": TEST_BUCKET,
            "Key": body["key"],
            "ContentType": "image/png",
        },
        "ExpiresIn": 300,
        "HttpMethod": "PUT",
    }

    thumbnail_key = f"thumbnails/{ticket_id}/{attachment_uuid}.jpg"
    before = client.get(f"/api/tickets/{ticket_id}")
    assert before.status_code == 200, before.text
    attachment = before.json()["attachment"]
    assert attachment["filename"] == "screenshot1.png"
    assert attachment["content_type"] == "image/png"
    assert attachment["thumbnail_url"] is None
    assert body["key"] in attachment["download_url"]
    assert "X-Amz-Expires=300" in attachment["download_url"]
    assert fake_s3.head_calls == [{"Bucket": TEST_BUCKET, "Key": thumbnail_key}]
    get_calls = [call for call in fake_s3.presign_calls if call["ClientMethod"] == "get_object"]
    assert len(get_calls) == 1
    assert get_calls[0]["Params"] == {"Bucket": TEST_BUCKET, "Key": body["key"]}
    assert get_calls[0]["ExpiresIn"] == 300

    fake_s3.existing_objects.add(thumbnail_key)
    after = client.get(f"/api/tickets/{ticket_id}")
    assert after.status_code == 200, after.text
    attachment_after = after.json()["attachment"]
    assert attachment_after["thumbnail_url"] is not None
    assert thumbnail_key in attachment_after["thumbnail_url"]
    assert "X-Amz-Expires=300" in attachment_after["thumbnail_url"]
    assert fake_s3.head_calls[-1] == {"Bucket": TEST_BUCKET, "Key": thumbnail_key}
    get_calls = [call for call in fake_s3.presign_calls if call["ClientMethod"] == "get_object"]
    assert len(get_calls) == 3
    assert get_calls[1]["Params"]["Key"] == body["key"]
    assert get_calls[2]["Params"] == {"Bucket": TEST_BUCKET, "Key": thumbnail_key}
    assert get_calls[2]["ExpiresIn"] == 300


def test_presign_pdf_has_no_thumbnail(client: TestClient, fake_s3: FakeS3):
    ticket = make_ticket(client)
    ticket_id = ticket["id"]

    presign = client.post(
        f"/api/tickets/{ticket_id}/attachment/presign",
        json={"filename": "network manual.pdf", "content_type": "application/pdf"},
    )
    assert presign.status_code == 200, presign.text
    key = presign.json()["key"]
    assert re.fullmatch(rf"attachments/{ticket_id}/{UUID_RE}/networkmanual\.pdf", key)
    assert presign.json()["headers"] == {"Content-Type": "application/pdf"}

    detail = client.get(f"/api/tickets/{ticket_id}")
    assert detail.status_code == 200
    attachment = detail.json()["attachment"]
    assert attachment["filename"] == "networkmanual.pdf"
    assert attachment["content_type"] == "application/pdf"
    assert attachment["thumbnail_url"] is None
    assert key in attachment["download_url"]
    assert fake_s3.head_calls == []
    get_calls = [call for call in fake_s3.presign_calls if call["ClientMethod"] == "get_object"]
    assert len(get_calls) == 1
    assert get_calls[0]["Params"]["Key"] == key


@pytest.mark.parametrize("content_type", ["image/png", "image/jpeg", "image/gif", "image/webp"])
def test_presign_accepts_all_image_types(client: TestClient, fake_s3: FakeS3, content_type: str):
    ticket = make_ticket(client)
    response = client.post(
        f"/api/tickets/{ticket['id']}/attachment/presign",
        json={"filename": "photo.bin", "content_type": content_type},
    )
    assert response.status_code == 200, response.text
    assert response.json()["headers"] == {"Content-Type": content_type}
    assert fake_s3.presign_calls[0]["Params"]["ContentType"] == content_type
    detail = client.get(f"/api/tickets/{ticket['id']}").json()
    assert detail["attachment"]["content_type"] == content_type
    assert fake_s3.head_calls and fake_s3.head_calls[0]["Key"].startswith("thumbnails/")


def test_presign_replaces_attachment_and_deletes_old_objects(client: TestClient, fake_s3: FakeS3):
    ticket = make_ticket(client)
    ticket_id = ticket["id"]

    first = client.post(
        f"/api/tickets/{ticket_id}/attachment/presign",
        json={"filename": "first.png", "content_type": "image/png"},
    ).json()
    first_match = re.fullmatch(rf"attachments/{ticket_id}/({UUID_RE})/first\.png", first["key"])
    assert first_match
    first_uuid = first_match.group(1)
    first_thumb = f"thumbnails/{ticket_id}/{first_uuid}.jpg"

    second = client.post(
        f"/api/tickets/{ticket_id}/attachment/presign",
        json={"filename": "second.jpg", "content_type": "image/jpeg"},
    ).json()
    second_match = re.fullmatch(rf"attachments/{ticket_id}/({UUID_RE})/second\.jpg", second["key"])
    assert second_match
    second_thumb = f"thumbnails/{ticket_id}/{second_match.group(1)}.jpg"

    deleted_keys = [call["Key"] for call in fake_s3.delete_calls]
    assert sorted(deleted_keys) == sorted([first["key"], first_thumb])
    assert {call["Bucket"] for call in fake_s3.delete_calls} == {TEST_BUCKET}

    detail = client.get(f"/api/tickets/{ticket_id}").json()
    assert detail["attachment"]["filename"] == "second.jpg"
    assert detail["attachment"]["content_type"] == "image/jpeg"
    assert second["key"] in detail["attachment"]["download_url"]

    fake_s3.existing_objects.add(second_thumb)
    detail_with_thumb = client.get(f"/api/tickets/{ticket_id}").json()
    assert second_thumb in detail_with_thumb["attachment"]["thumbnail_url"]
    assert detail_with_thumb["attachment"]["filename"] == "second.jpg"


def test_presign_replace_succeeds_when_old_object_cleanup_fails(client: TestClient, fake_s3: FakeS3):
    ticket = make_ticket(client)
    ticket_id = ticket["id"]
    first = client.post(
        f"/api/tickets/{ticket_id}/attachment/presign",
        json={"filename": "first.png", "content_type": "image/png"},
    )
    assert first.status_code == 200

    fake_s3.fail_delete = True
    second = client.post(
        f"/api/tickets/{ticket_id}/attachment/presign",
        json={"filename": "second.pdf", "content_type": "application/pdf"},
    )
    assert second.status_code == 200, second.text
    assert len(fake_s3.delete_calls) == 2
    detail = client.get(f"/api/tickets/{ticket_id}").json()
    assert detail["attachment"]["filename"] == "second.pdf"
    assert detail["attachment"]["content_type"] == "application/pdf"


def test_presign_with_s3_error_on_head_returns_null_thumbnail(client: TestClient, fake_s3: FakeS3):
    ticket = make_ticket(client)
    response = client.post(
        f"/api/tickets/{ticket['id']}/attachment/presign",
        json={"filename": "image.png", "content_type": "image/png"},
    )
    assert response.status_code == 200

    def failing_head_object(Bucket: str, Key: str):
        raise ClientError({"Error": {"Code": "AccessDenied", "Message": "denied"}}, "HeadObject")

    fake_s3.head_object = failing_head_object  # type: ignore[method-assign]
    detail = client.get(f"/api/tickets/{ticket['id']}")
    assert detail.status_code == 200
    assert detail.json()["attachment"]["thumbnail_url"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {"filename": "a.png", "content_type": "text/html"},
        {"filename": "a.png", "content_type": "image/svg+xml"},
        {"filename": "a.png", "content_type": "application/octet-stream"},
        {"filename": "a.png", "content_type": ""},
        {"filename": "a.png"},
        {"filename": "", "content_type": "image/png"},
        {"filename": "   ", "content_type": "image/png"},
        {"filename": "???", "content_type": "image/png"},
        {"filename": "...", "content_type": "image/png"},
        {"filename": "/", "content_type": "image/png"},
        {"content_type": "image/png"},
        {"filename": "a" * 501, "content_type": "image/png"},
    ],
)
def test_presign_validation_errors(client: TestClient, fake_s3: FakeS3, payload: dict):
    ticket = make_ticket(client)
    response = client.post(f"/api/tickets/{ticket['id']}/attachment/presign", json=payload)
    assert response.status_code == 400, response.text
    assert isinstance(response.json().get("detail"), str) and response.json()["detail"]
    assert fake_s3.presign_calls == []
    detail = client.get(f"/api/tickets/{ticket['id']}").json()
    assert detail["attachment"] is None


def test_presign_accepts_all_allowed_content_types(client: TestClient):
    ticket = make_ticket(client)
    for filename, content_type in [
        ("a.png", "image/png"),
        ("b.jpeg", "image/jpeg"),
        ("c.gif", "image/gif"),
        ("d.webp", "image/webp"),
        ("e.pdf", "application/pdf"),
    ]:
        response = client.post(
            f"/api/tickets/{ticket['id']}/attachment/presign",
            json={"filename": filename, "content_type": content_type},
        )
        assert response.status_code == 200, f"{content_type}: {response.text}"


def test_presign_on_missing_ticket_returns_404(client: TestClient, fake_s3: FakeS3):
    response = client.post(
        "/api/tickets/99999/attachment/presign",
        json={"filename": "a.png", "content_type": "image/png"},
    )
    assert response.status_code == 404
    assert response.json() == {"detail": "ticket not found"}
    assert fake_s3.presign_calls == []


def test_presign_without_storage_returns_503(db_settings: Settings, fake_s3: FakeS3):
    settings = Settings(
        database_url=db_settings.database_url,
        s3_attachments_bucket=None,
        aws_region="us-east-1",
        app_version="test-sha",
    )
    app = create_app(settings=settings, s3_client=fake_s3, startup_timeout_seconds=5)
    with TestClient(app) as client:
        ticket = make_ticket(client)
        response = client.post(
            f"/api/tickets/{ticket['id']}/attachment/presign",
            json={"filename": "a.png", "content_type": "image/png"},
        )
        assert response.status_code == 503
        assert response.json() == {"detail": "attachment storage not configured"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("report.pdf", "report.pdf"),
        ("../../etc/passwd", "passwd"),
        ("C:\\Users\\me\\screen shot (1).PNG", "screenshot1.PNG"),
        ("...", ""),
        ("???", ""),
        ("", ""),
        ("x" * 300, "x" * 255),
    ],
)
def test_sanitize_filename(raw: str, expected: str):
    assert sanitize_filename(raw) == expected
    assert "/" not in sanitize_filename(raw)
    assert "\\" not in sanitize_filename(raw)


def test_get_ticket_detail_404_does_not_call_s3(client: TestClient, fake_s3: FakeS3):
    response = client.get("/api/tickets/99999")
    assert response.status_code == 404
    assert fake_s3.presign_calls == []
    assert fake_s3.head_calls == []
