"""Receive small, allowlisted anonymous counters."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from api.deps import get_db
from api.trending import enforce_view_rate_limit
from core.funnel import Event, Source, increment

router = APIRouter()
MAX_BODY_BYTES = 128


class FunnelEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event: Event
    source: Source


async def read_event(request: Request) -> FunnelEvent:
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "Funnel event too large")
        body.extend(chunk)
    try:
        return FunnelEvent.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "Invalid funnel event") from None


@router.post("/funnel", status_code=204, dependencies=[Depends(enforce_view_rate_limit)])
def record_event(
    request: Request, event: FunnelEvent = Depends(read_event), db: Session = Depends(get_db)
) -> Response:
    if request.headers.get("DNT") == "1" or request.headers.get("Sec-GPC") == "1":
        return Response(status_code=204)
    try:
        increment(db, event.event, event.source)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        return Response(status_code=503)
    return Response(status_code=204)
