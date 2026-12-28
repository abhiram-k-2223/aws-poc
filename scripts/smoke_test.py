#!/usr/bin/env python3
"""End-to-end smoke test for TicketDesk.

Standard library only. Usage:
    python3 scripts/smoke_test.py [BASE_URL]
BASE_URL can also come from the environment. Exits non-zero on any failure.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAFklEQVR4nGPkz45hYGBgYmBgYGBgAAAJ5QDaBqXpgAAAAABJRU5ErkJggg=="
)
TINY_PNG = PNG_BYTES
PNG_CONTENT_TYPE = "image/png"
JPEG_MAGIC = b"\xff\xd8\xff"
REQUIRED_STATUSES = ("OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED")
REQUIRED_PRIORITIES = ("LOW", "MEDIUM", "HIGH", "URGENT")
THUMBNAIL_TIMEOUT_SECONDS = 60
THUMBNAIL_POLL_SECONDS = 2
USER_AGENT = "TicketDesk-smoke-test/1.0"


class SmokeFailure(Exception):
    """A single smoke-test assertion failed."""


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


def snippet(body: bytes, limit: int = 240) -> str:
    text = body.decode("utf-8", errors="replace").strip().replace("\n", " ")
    return text[:limit] + ("…" if len(text) > limit else "")


def safe_url(url: str) -> str:
    """Strip query strings so presigned credentials never appear in output."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def http_request(
    method: str,
    url: str,
    *,
    json_body: dict | None = None,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30,
) -> tuple[int, dict[str, str], bytes]:
    request_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, */*"}
    if headers:
        request_headers.update(headers)
    payload = data
    if json_body is not None:
        payload = json.dumps(json_body).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(url, data=payload, method=method, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            response_headers = {key.lower(): value for key, value in response.headers.items()}
            return response.status, response_headers, response.read()
    except urllib.error.HTTPError as error:
        try:
            error_body = error.read()
        except Exception:  # noqa: BLE001 - error body is best-effort diagnostics
            error_body = b""
        response_headers = {
            key.lower(): value for key, value in (error.headers.items() if error.headers else [])
        }
        return error.code, response_headers, error_body
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        shown = safe_url(url) if "X-Amz-" in url else url
        raise SmokeFailure(f"{method} {shown} failed: {error}") from error


def decode_json(body: bytes, label: str) -> dict:
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SmokeFailure(f"{label}: response was not valid JSON ({snippet(body)!r})") from error
    expect(isinstance(parsed, dict), f"{label}: expected a JSON object")
    return parsed


def step_health_and_root(base_url: str, ctx: dict) -> None:
    status, _, body = http_request("GET", f"{base_url}/health")
    expect(status == 200, f"GET /health returned {status}: {snippet(body)}")
    health = decode_json(body, "GET /health")
    expect(health.get("status") == "ok", f"GET /health status was {health.get('status')!r}")
    expect(
        health.get("database") == "ok",
        f"GET /health reports database={health.get('database')!r}; the API needs a configured database",
    )

    status, _, body = http_request("GET", f"{base_url}/")
    expect(status == 200, f"GET / returned {status}: {snippet(body)}")


def step_create_ticket(base_url: str, ctx: dict) -> None:
    title = f"[smoke] pipeline test {datetime.now(timezone.utc).isoformat()} {uuid.uuid4().hex[:8]}"
    payload = {
        "title": title[:200],
        "description": "Created by scripts/smoke_test.py to verify the deployed stack end to end.",
        "category": "SOFTWARE",
        "priority": "HIGH",
    }
    status, _, body = http_request("POST", f"{base_url}/api/tickets", json_body=payload)
    expect(status == 201, f"POST /api/tickets returned {status}: {snippet(body)}")
    ticket = decode_json(body, "POST /api/tickets")
    ticket_id = ticket.get("id")
    expect(isinstance(ticket_id, int), f"POST /api/tickets returned no integer id: {ticket!r}")
    expect(ticket.get("status") == "OPEN", f"new ticket status was {ticket.get('status')!r}, expected OPEN")
    ctx["ticket_id"] = ticket_id
    ctx["title"] = payload["title"]


def step_filter_tickets(base_url: str, ctx: dict) -> None:
    query = urllib.parse.urlencode(
        {"status": "OPEN", "priority": "HIGH", "category": "SOFTWARE"}
    )
    status, _, body = http_request("GET", f"{base_url}/api/tickets?{query}")
    expect(status == 200, f"GET /api/tickets?{query} returned {status}: {snippet(body)}")
    tickets = json.loads(body.decode("utf-8"))
    expect(isinstance(tickets, list), "GET /api/tickets did not return a JSON array")
    expect(
        any(isinstance(item, dict) and item.get("id") == ctx["ticket_id"] for item in tickets),
        f"ticket {ctx['ticket_id']} was not returned by the status/priority/category filter",
    )


def step_status_workflow(base_url: str, ctx: dict) -> None:
    ticket_id = ctx["ticket_id"]
    for next_status in ("IN_PROGRESS", "RESOLVED", "CLOSED"):
        status, _, body = http_request(
            "PATCH",
            f"{base_url}/api/tickets/{ticket_id}/status",
            json_body={"status": next_status},
        )
        expect(status == 200, f"PATCH status {next_status} returned {status}: {snippet(body)}")
        updated = decode_json(body, f"PATCH status {next_status}")
        expect(
            updated.get("status") == next_status,
            f"status was {updated.get('status')!r} after moving to {next_status}",
        )

    # Basic invalid-transition check on a second ticket: OPEN -> RESOLVED must be rejected.
    second_payload = {
        "title": f"[smoke] invalid transition check {uuid.uuid4().hex[:8]}",
        "description": "Second ticket used to verify forward-only status transitions.",
        "category": "SOFTWARE",
        "priority": "HIGH",
    }
    status, _, body = http_request("POST", f"{base_url}/api/tickets", json_body=second_payload)
    expect(status == 201, f"POST second ticket returned {status}: {snippet(body)}")
    second = decode_json(body, "POST second ticket")
    status, _, body = http_request(
        "PATCH",
        f"{base_url}/api/tickets/{second['id']}/status",
        json_body={"status": "RESOLVED"},
    )
    expect(
        status == 409,
        f"invalid transition OPEN -> RESOLVED returned {status}, expected 409: {snippet(body)}",
    )


def step_comments(base_url: str, ctx: dict) -> None:
    ticket_id = ctx["ticket_id"]
    comment_body = f"Smoke test comment {uuid.uuid4().hex[:8]}"
    status, _, body = http_request(
        "POST",
        f"{base_url}/api/tickets/{ticket_id}/comments",
        json_body={"body": comment_body},
    )
    expect(status == 201, f"POST comment returned {status}: {snippet(body)}")
    comment = decode_json(body, "POST comment")
    expect(comment.get("author") == "demo-user", f"comment author was {comment.get('author')!r}")

    status, _, body = http_request("GET", f"{base_url}/api/tickets/{ticket_id}")
    expect(status == 200, f"GET ticket returned {status}: {snippet(body)}")
    detail = decode_json(body, "GET ticket")
    comments = detail.get("comments")
    expect(isinstance(comments, list), "ticket detail has no comments array")
    expect(
        any(
            isinstance(item, dict)
            and item.get("id") == comment.get("id")
            and item.get("body") == comment_body
            for item in comments
        ),
        "newly created comment was not included in GET /api/tickets/{id}",
    )


def step_dashboard_counts(base_url: str, ctx: dict) -> None:
    status, _, body = http_request("GET", f"{base_url}/api/dashboard/counts")
    expect(status == 200, f"GET /api/dashboard/counts returned {status}: {snippet(body)}")
    counts = decode_json(body, "GET /api/dashboard/counts")
    by_status = counts.get("by_status")
    by_priority = counts.get("by_priority")
    expect(isinstance(by_status, dict), "dashboard counts missing by_status")
    expect(isinstance(by_priority, dict), "dashboard counts missing by_priority")
    for key in REQUIRED_STATUSES:
        expect(key in by_status, f"dashboard counts missing by_status.{key}")
    for key in REQUIRED_PRIORITIES:
        expect(key in by_priority, f"dashboard counts missing by_priority.{key}")
    expect(
        isinstance(by_status.get("CLOSED"), int) and by_status["CLOSED"] >= 1,
        f"dashboard CLOSED count was {by_status.get('CLOSED')!r}, expected >= 1",
    )


def step_attachment_end_to_end(base_url: str, ctx: dict) -> None:
    ticket_id = ctx["ticket_id"]
    status, _, body = http_request(
        "POST",
        f"{base_url}/api/tickets/{ticket_id}/attachment/presign",
        json_body={"filename": "smoke.png", "content_type": PNG_CONTENT_TYPE},
    )
    expect(status == 200, f"POST attachment presign returned {status}: {snippet(body)}")
    presign = decode_json(body, "POST attachment presign")
    upload_url = presign.get("upload_url")
    expect(
        isinstance(upload_url, str) and upload_url.startswith(("http://", "https://")),
        "presign response has no usable upload_url",
    )
    expect(presign.get("method") == "PUT", f"presign method was {presign.get('method')!r}, expected PUT")
    headers = presign.get("headers") or {"Content-Type": PNG_CONTENT_TYPE}
    key = presign.get("key", "")
    ctx["attachment_key"] = key

    status, _, body = http_request(
        "PUT", upload_url, data=TINY_PNG, headers=headers, timeout=60
    )
    expect(
        200 <= status < 300,
        f"PUT {safe_url(upload_url)} returned {status}: {snippet(body)}",
    )

    deadline = time.monotonic() + THUMBNAIL_TIMEOUT_SECONDS
    attachment = None
    last_state = "attachment is null"
    while True:
        status, _, body = http_request("GET", f"{base_url}/api/tickets/{ticket_id}")
        expect(status == 200, f"GET ticket while polling thumbnail returned {status}: {snippet(body)}")
        detail = decode_json(body, "GET ticket while polling thumbnail")
        attachment = detail.get("attachment")
        if isinstance(attachment, dict):
            if attachment.get("thumbnail_url"):
                break
            last_state = (
                f"attachment={attachment.get('filename')!r}, thumbnail_url is still null"
            )
        else:
            last_state = "attachment is null"
        if time.monotonic() >= deadline:
            raise SmokeFailure(
                f"thumbnail_url did not appear within {THUMBNAIL_TIMEOUT_SECONDS}s ({last_state})"
            )
        time.sleep(THUMBNAIL_POLL_SECONDS)

    thumbnail_url = attachment["thumbnail_url"]
    download_url = attachment.get("download_url")
    expect(isinstance(download_url, str) and download_url, "attachment.download_url is missing")

    status, _, thumbnail_bytes = http_request("GET", thumbnail_url, timeout=30)
    expect(status == 200, f"GET thumbnail URL returned {status}: {snippet(thumbnail_bytes)}")
    expect(
        thumbnail_bytes.startswith(JPEG_MAGIC),
        "thumbnail response was not JPEG bytes (Lambda may not have generated it yet)",
    )

    status, _, downloaded = http_request("GET", download_url, timeout=30)
    expect(status == 200, f"GET download URL returned {status}: {snippet(downloaded)}")
    expect(downloaded == TINY_PNG, "downloaded attachment bytes did not match the uploaded PNG")


STEPS = [
    ("health and root", step_health_and_root),
    ("create ticket", step_create_ticket),
    ("filter tickets", step_filter_tickets),
    ("status workflow and invalid transition 409", step_status_workflow),
    ("comments", step_comments),
    ("dashboard counts", step_dashboard_counts),
    ("attachment presign, S3 upload, Lambda thumbnail, download", step_attachment_end_to_end),
]


def main(argv: list[str]) -> int:
    if len(argv) > 2:
        print(f"usage: {argv[0]} [BASE_URL]", file=sys.stderr)
        return 2
    raw_base = argv[1] if len(argv) == 2 else os.environ.get("BASE_URL", "")
    base_url = raw_base.strip().rstrip("/")
    if not base_url:
        print(f"usage: {argv[0]} [BASE_URL]  (or set BASE_URL in the environment)", file=sys.stderr)
        return 2

    print(f"TicketDesk smoke test against {base_url}")
    ctx: dict = {}
    passed = 0
    failure: str | None = None

    for index, (name, step) in enumerate(STEPS, start=1):
        try:
            step(base_url, ctx)
        except SmokeFailure as error:
            print(f"[{index}/{len(STEPS)}] FAIL {name}: {error}")
            failure = f"{name}: {error}"
            break
        except Exception as error:  # noqa: BLE001 - always print a concise summary
            print(f"[{index}/{len(STEPS)}] FAIL {name}: unexpected {type(error).__name__}: {error}")
            failure = f"{name}: {type(error).__name__}: {error}"
            break
        passed += 1
        print(f"[{index}/{len(STEPS)}] PASS {name}")

    if failure:
        skipped = len(STEPS) - passed - 1
        print(f"RESULT: FAIL ({passed} passed, 1 failed, {skipped} skipped)")
        return 1

    print(f"RESULT: PASS ({passed}/{len(STEPS)} checks passed)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
