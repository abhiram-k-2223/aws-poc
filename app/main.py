"""TicketDesk FastAPI application."""

from __future__ import annotations

import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from .config import (
    STARTUP_TIMEOUT_SECONDS,
    Settings,
    resolve_runtime_settings,
    settings_from_env,
)
from .db import create_db_engine, init_database
from .models import Attachment, Comment, Ticket
from .schemas import (
    IMAGE_ATTACHMENT_TYPES,
    AttachmentOut,
    Category,
    CommentCreate,
    CommentOut,
    DashboardCountsOut,
    HealthOut,
    PresignOut,
    PresignRequest,
    Priority,
    Status,
    TicketCreate,
    TicketDetailOut,
    TicketOut,
    TicketStatusUpdate,
)

logger = logging.getLogger(__name__)

NEXT_STATUS: dict[str, str | None] = {
    Status.OPEN.value: Status.IN_PROGRESS.value,
    Status.IN_PROGRESS.value: Status.RESOLVED.value,
    Status.RESOLVED.value: Status.CLOSED.value,
    Status.CLOSED.value: None,
}
PRESIGN_EXPIRES_SECONDS = 300
_SANITIZE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._-]")


def sanitize_filename(raw: str) -> str:
    """Reduce a client filename to a safe S3 key segment."""
    basename = raw.replace("\\", "/").rsplit("/", 1)[-1]
    cleaned = _SANITIZE_FILENAME_RE.sub("", basename)
    cleaned = cleaned[:255]
    if not cleaned or not cleaned.strip("."):
        return ""
    return cleaned


def _get_engine(request: Request) -> Any:
    return getattr(request.app.state, "engine", None)


def get_session(request: Request) -> Iterator[Session]:
    engine = _get_engine(request)
    if engine is None:
        raise HTTPException(status_code=503, detail="database not configured")
    with Session(engine) as session:
        yield session


def _get_s3(request: Request) -> Any:
    settings: Settings = request.app.state.settings
    if not settings.s3_attachments_bucket:
        raise HTTPException(status_code=503, detail="attachment storage not configured")
    client = getattr(request.app.state, "s3_client", None)
    if client is None:
        client = boto3.client(
            "s3",
            region_name=settings.aws_region,
            config=Config(signature_version="s3v4"),
        )
        request.app.state.s3_client = client
    return client


def _presigned_get(s3: Any, bucket: str, key: str) -> str:
    return s3.generate_presigned_url(
        ClientMethod="get_object",
        Params={"Bucket": bucket, "Key": key},
        ExpiresIn=PRESIGN_EXPIRES_SECONDS,
    )


def _get_ticket_or_404(session: Session, ticket_id: int) -> Ticket:
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="ticket not found")
    return ticket


def _list_ticket_comments(session: Session, ticket_id: int) -> list[Comment]:
    return list(
        session.scalars(
            select(Comment)
            .where(Comment.ticket_id == ticket_id)
            .order_by(Comment.created_at.asc(), Comment.id.asc())
        ).all()
    )


def _build_ticket_detail(
    ticket: Ticket,
    comments: list[Comment],
    attachment: Attachment | None,
    request: Request,
) -> TicketDetailOut:
    attachment_out: AttachmentOut | None = None
    if attachment is not None:
        settings: Settings = request.app.state.settings
        bucket = settings.s3_attachments_bucket
        if not bucket:
            raise HTTPException(status_code=503, detail="attachment storage not configured")
        s3 = _get_s3(request)
        download_url = _presigned_get(s3, bucket, attachment.s3_key)
        thumbnail_url: str | None = None
        if attachment.thumbnail_key:
            try:
                s3.head_object(Bucket=bucket, Key=attachment.thumbnail_key)
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", "unknown"))
                if code not in {"404", "NoSuchKey", "NotFound"}:
                    logger.warning(
                        "Thumbnail existence check failed (%s); returning null thumbnail_url",
                        code,
                    )
            else:
                thumbnail_url = _presigned_get(s3, bucket, attachment.thumbnail_key)
        attachment_out = AttachmentOut(
            filename=attachment.filename,
            content_type=attachment.content_type,
            download_url=download_url,
            thumbnail_url=thumbnail_url,
        )

    ticket_out = TicketOut.model_validate(ticket)
    return TicketDetailOut(
        **ticket_out.model_dump(),
        comments=[CommentOut.model_validate(comment) for comment in comments],
        attachment=attachment_out,
    )


def create_app(
    settings: Settings | None = None,
    s3_client: Any | None = None,
    startup_timeout_seconds: float = STARTUP_TIMEOUT_SECONDS,
) -> FastAPI:
    """Create the FastAPI app.

    Tests pass explicit Settings and a mocked S3 client; production calls
    create_app() with no arguments and resolves runtime configuration in lifespan.
    """
    injected_settings = settings
    initial_settings = settings if settings is not None else settings_from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        startup_started = time.monotonic()
        deadline = startup_started + startup_timeout_seconds
        if injected_settings is not None:
            effective = injected_settings
        elif initial_settings.app_config_prefix:
            effective = resolve_runtime_settings(
                initial_settings, timeout_seconds=startup_timeout_seconds
            )
        else:
            effective = initial_settings

        app.state.settings = effective
        engine = None
        if effective.database_url is not None:
            engine = create_db_engine(effective.database_url)
            try:
                init_database(
                    engine,
                    deadline=deadline,
                    timeout_seconds=startup_timeout_seconds,
                )
            except Exception:
                engine.dispose()
                raise
            app.state.engine = engine
            logger.info("Database ready")
        else:
            logger.info("Starting without database configuration; ticket API returns 503")

        try:
            yield
        finally:
            app.state.engine = None
            if engine is not None:
                engine.dispose()

    app = FastAPI(title="TicketDesk API", version="1.0.0", lifespan=lifespan)
    app.state.settings = initial_settings
    app.state.engine = None
    app.state.s3_client = s3_client

    @app.middleware("http")
    async def require_database_for_api(request: Request, call_next):
        if request.url.path.startswith("/api/") and _get_engine(request) is None:
            return JSONResponse(status_code=503, content={"detail": "database not configured"})
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        messages: list[str] = []
        for error in exc.errors():
            location = ".".join(
                str(part)
                for part in error.get("loc", ())
                if part not in ("body", "query", "path")
            )
            message = str(error.get("msg", "invalid value"))
            messages.append(f"{location}: {message}" if location else message)
        return JSONResponse(
            status_code=400,
            content={"detail": "; ".join(messages) or "invalid request"},
        )

    @app.exception_handler(OperationalError)
    async def database_operational_error_handler(
        request: Request, exc: OperationalError
    ) -> JSONResponse:
        logger.warning("Database operation failed (%s)", type(exc).__name__)
        return JSONResponse(status_code=503, content={"detail": "database unavailable"})

    @app.get("/", include_in_schema=False, response_model=None)
    def root(request: Request):
        current: Settings = request.app.state.settings
        if current.serve_static and current.frontend_dir:
            index_file = Path(current.frontend_dir) / "index.html"
            if index_file.is_file():
                return FileResponse(index_file)
        return {
            "service": "ticketdesk-api",
            "status": "ok",
            "version": current.app_version,
        }

    @app.get("/health", response_model=HealthOut)
    def health(request: Request):
        engine = _get_engine(request)
        if engine is None:
            return HealthOut(status="ok", database="not_configured")
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception as exc:  # noqa: BLE001 - health must always answer
            logger.warning("Health check failed (%s)", type(exc).__name__)
            return JSONResponse(
                status_code=503,
                content={"status": "unhealthy", "database": "unavailable"},
            )
        return HealthOut(status="ok", database="ok")

    @app.post("/api/tickets", response_model=TicketOut, status_code=201)
    def create_ticket(
        payload: TicketCreate,
        session: Session = Depends(get_session),
    ) -> TicketOut:
        now = datetime.now(timezone.utc)
        ticket = Ticket(
            title=payload.title,
            description=payload.description,
            category=payload.category.value,
            priority=payload.priority.value,
            status=Status.OPEN.value,
            created_at=now,
            updated_at=now,
        )
        session.add(ticket)
        session.commit()
        session.refresh(ticket)
        return TicketOut.model_validate(ticket)

    @app.get("/api/tickets", response_model=list[TicketOut])
    def list_tickets(
        status: Status | None = None,
        priority: Priority | None = None,
        category: Category | None = None,
        session: Session = Depends(get_session),
    ) -> list[TicketOut]:
        statement = select(Ticket)
        if status is not None:
            statement = statement.where(Ticket.status == status.value)
        if priority is not None:
            statement = statement.where(Ticket.priority == priority.value)
        if category is not None:
            statement = statement.where(Ticket.category == category.value)
        statement = statement.order_by(Ticket.created_at.desc(), Ticket.id.desc())
        tickets = session.scalars(statement).all()
        return [TicketOut.model_validate(ticket) for ticket in tickets]

    @app.get("/api/tickets/{ticket_id}", response_model=TicketDetailOut)
    def get_ticket(
        ticket_id: int,
        request: Request,
        session: Session = Depends(get_session),
    ) -> TicketDetailOut:
        ticket = _get_ticket_or_404(session, ticket_id)
        comments = _list_ticket_comments(session, ticket_id)
        attachment = session.scalar(
            select(Attachment).where(Attachment.ticket_id == ticket_id)
        )
        return _build_ticket_detail(ticket, comments, attachment, request)

    @app.patch("/api/tickets/{ticket_id}/status", response_model=TicketOut)
    def update_ticket_status(
        ticket_id: int,
        payload: TicketStatusUpdate,
        session: Session = Depends(get_session),
    ) -> TicketOut:
        ticket = _get_ticket_or_404(session, ticket_id)
        expected_next = NEXT_STATUS.get(ticket.status)
        if payload.status.value != expected_next:
            raise HTTPException(
                status_code=409,
                detail=f"invalid status transition: {ticket.status} -> {payload.status.value}",
            )
        ticket.status = payload.status.value
        ticket.updated_at = datetime.now(timezone.utc)
        session.commit()
        session.refresh(ticket)
        return TicketOut.model_validate(ticket)

    @app.get("/api/tickets/{ticket_id}/comments", response_model=list[CommentOut])
    def list_comments(
        ticket_id: int,
        session: Session = Depends(get_session),
    ) -> list[CommentOut]:
        _get_ticket_or_404(session, ticket_id)
        comments = _list_ticket_comments(session, ticket_id)
        return [CommentOut.model_validate(comment) for comment in comments]

    @app.post("/api/tickets/{ticket_id}/comments", response_model=CommentOut, status_code=201)
    def create_comment(
        ticket_id: int,
        payload: CommentCreate,
        session: Session = Depends(get_session),
    ) -> CommentOut:
        _get_ticket_or_404(session, ticket_id)
        comment = Comment(
            ticket_id=ticket_id,
            body=payload.body,
            author="demo-user",
            created_at=datetime.now(timezone.utc),
        )
        session.add(comment)
        session.commit()
        session.refresh(comment)
        return CommentOut.model_validate(comment)

    @app.post(
        "/api/tickets/{ticket_id}/attachment/presign",
        response_model=PresignOut,
    )
    def presign_attachment(
        ticket_id: int,
        payload: PresignRequest,
        request: Request,
        session: Session = Depends(get_session),
    ) -> PresignOut:
        ticket = _get_ticket_or_404(session, ticket_id)
        settings: Settings = request.app.state.settings
        bucket = settings.s3_attachments_bucket
        if not bucket:
            raise HTTPException(status_code=503, detail="attachment storage not configured")

        filename = sanitize_filename(payload.filename)
        if not filename:
            raise HTTPException(status_code=400, detail="filename is invalid")

        s3 = _get_s3(request)
        attachment_uuid = str(uuid.uuid4())
        s3_key = f"attachments/{ticket.id}/{attachment_uuid}/{filename}"
        thumbnail_key = (
            f"thumbnails/{ticket.id}/{attachment_uuid}.jpg"
            if payload.content_type in IMAGE_ATTACHMENT_TYPES
            else None
        )
        upload_url = s3.generate_presigned_url(
            ClientMethod="put_object",
            Params={
                "Bucket": bucket,
                "Key": s3_key,
                "ContentType": payload.content_type,
            },
            ExpiresIn=PRESIGN_EXPIRES_SECONDS,
            HttpMethod="PUT",
        )

        existing = session.scalar(
            select(Attachment).where(Attachment.ticket_id == ticket.id)
        )
        old_keys: list[str] = []
        if existing is not None:
            old_keys = [key for key in (existing.s3_key, existing.thumbnail_key) if key]
            existing.s3_key = s3_key
            existing.thumbnail_key = thumbnail_key
            existing.filename = filename
            existing.content_type = payload.content_type
            existing.created_at = datetime.now(timezone.utc)
        else:
            session.add(
                Attachment(
                    ticket_id=ticket.id,
                    s3_key=s3_key,
                    thumbnail_key=thumbnail_key,
                    filename=filename,
                    content_type=payload.content_type,
                    created_at=datetime.now(timezone.utc),
                )
            )
        session.commit()

        for old_key in old_keys:
            try:
                s3.delete_object(Bucket=bucket, Key=old_key)
            except Exception as exc:  # noqa: BLE001 - cleanup is best-effort
                logger.warning(
                    "Could not delete replaced attachment object (%s)",
                    type(exc).__name__,
                )

        return PresignOut(
            upload_url=upload_url,
            method="PUT",
            headers={"Content-Type": payload.content_type},
            key=s3_key,
        )

    @app.get("/api/dashboard/counts", response_model=DashboardCountsOut)
    def dashboard_counts(session: Session = Depends(get_session)) -> DashboardCountsOut:
        by_status = {item.value: 0 for item in Status}
        for status_value, count in session.execute(
            select(Ticket.status, func.count()).group_by(Ticket.status)
        ):
            if status_value in by_status:
                by_status[status_value] = int(count)

        by_priority = {item.value: 0 for item in Priority}
        for priority_value, count in session.execute(
            select(Ticket.priority, func.count()).group_by(Ticket.priority)
        ):
            if priority_value in by_priority:
                by_priority[priority_value] = int(count)

        return DashboardCountsOut(by_status=by_status, by_priority=by_priority)

    if initial_settings.serve_static:
        frontend_dir = Path(initial_settings.frontend_dir)
        if (frontend_dir / "index.html").is_file():
            app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
        else:
            logger.warning("SERVE_STATIC is enabled but %s/index.html was not found", frontend_dir)

    return app


app = create_app()
