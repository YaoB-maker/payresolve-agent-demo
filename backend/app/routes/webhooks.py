from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from ..domain.errors import DomainNotFoundError
from ..domain.ops import webhook_events_payload
from ..domain.webhooks import ingest_webhook, process_webhook_event
from ..services.audit import lock_for
from .deps import AuthUser, DbSession


router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


@router.get("/events")
def get_webhook_events(
    _user: AuthUser,
    db: DbSession,
    limit: int = 200,
) -> dict:
    return webhook_events_payload(db, limit=limit)


@router.get("/events/{event_id}")
def get_webhook_event(event_id: str, _user: AuthUser, db: DbSession) -> dict:
    from ..models import WebhookEvent
    from ..domain.webhooks import webhook_event_dict

    event = db.get(WebhookEvent, event_id)
    if not event:
        raise DomainNotFoundError(f"Webhook 事件不存在：{event_id}")
    detail = webhook_event_dict(event)
    return {"event": detail, "item": detail}


@router.post("/{provider_id}")
async def post_webhook(provider_id: str, request: Request, db: DbSession) -> JSONResponse:
    raw_body = await request.body()
    signature = (
        request.headers.get("x-webhook-signature")
        or request.headers.get("x-signature")
        or ""
    )
    timestamp = (
        request.headers.get("x-webhook-timestamp")
        or request.headers.get("x-timestamp")
        or ""
    )
    event_id_header = request.headers.get("x-webhook-id")
    with lock_for(f"webhook:{provider_id}"):
        result = ingest_webhook(
            db,
            provider_id=provider_id,
            payload_bytes=raw_body,
            signature=signature,
            timestamp=timestamp,
            event_id_header=event_id_header,
        )
        db.commit()
        if not result.get("accepted"):
            return JSONResponse(status_code=int(result["status_code"]), content=result)
        event = result["event"]
        if result.get("duplicate"):
            response = {
                **result,
                "status_code": 200,
                "processing": {"duplicate": True, "applied": False},
            }
            return JSONResponse(status_code=200, content=response)
        processing = process_webhook_event(db, event["id"])
        db.commit()
        response = {
            "accepted": True,
            "duplicate": False,
            "status_code": int(result.get("status_code", 202)),
            **processing,
        }
        return JSONResponse(status_code=int(result.get("status_code", 202)), content=response)
