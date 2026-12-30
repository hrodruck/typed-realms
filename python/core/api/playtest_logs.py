"""Read-only HTTP routes for website playtest log viewing.

Disabled (404) unless PLAYTEST_LOGS_TOKEN is set. Auth is a Bearer token
compared in constant time. GAME_CLIENT_TOKEN is never accepted here.
"""

from __future__ import annotations

import asyncio
import hmac
import os
from typing import Optional

from fastapi import FastAPI, Header, HTTPException, Query

from core.logging import playtest_logs as logs


def playtest_logs_token() -> str:
    return (os.environ.get("PLAYTEST_LOGS_TOKEN") or "").strip()


def api_enabled() -> bool:
    return bool(playtest_logs_token())


def _tokens_match(provided: str, expected: str) -> bool:
    left = provided.encode("utf-8")
    right = expected.encode("utf-8")
    if len(left) != len(right):
        hmac.compare_digest(right, right)
        return False
    return hmac.compare_digest(left, right)


def _bearer_token(authorization: Optional[str]) -> str:
    if not authorization:
        return ""
    scheme, _, rest = authorization.partition(" ")
    if scheme.lower() != "bearer":
        return ""
    return rest.strip()


def require_playtest_logs_auth(authorization: Optional[str]) -> None:
    expected = playtest_logs_token()
    if not expected:
        raise HTTPException(status_code=404, detail="Not Found")
    provided = _bearer_token(authorization)
    if not provided or not _tokens_match(provided, expected):
        raise HTTPException(status_code=401, detail="Invalid token")


def register_playtest_logs_routes(app: FastAPI) -> None:
    @app.get("/playtest-logs/sessions")
    async def list_playtest_sessions(
        hours: float = Query(default=24),
        limit: int = Query(default=50),
        cohort: Optional[str] = Query(default=None),
        include_untagged: bool = Query(default=False),
        authorization: Optional[str] = Header(default=None),
    ) -> dict:
        require_playtest_logs_auth(authorization)
        sessions = await asyncio.to_thread(
            logs.list_session_summaries,
            hours=hours,
            limit=limit,
            cohort=cohort,
            include_untagged=include_untagged,
        )
        return {"now": logs.utc_now_iso(), "sessions": sessions}

    @app.get("/playtest-logs/sessions/{session_id}/events")
    async def playtest_session_events(
        session_id: str,
        cursor: Optional[str] = Query(default=None),
        limit: int = Query(default=500),
        authorization: Optional[str] = Header(default=None),
    ) -> dict:
        require_playtest_logs_auth(authorization)
        if not logs.valid_session_id(session_id):
            raise HTTPException(status_code=404, detail="Unknown session")
        try:
            page = await asyncio.to_thread(
                logs.read_events,
                session_id,
                cursor=cursor,
                limit=limit,
            )
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid cursor")
        if page is None:
            raise HTTPException(status_code=404, detail="Unknown session")
        return {
            "now": logs.utc_now_iso(),
            "session_id": page["session_id"],
            "records": page["records"],
            "cursor": page["cursor"],
            "has_more": page["has_more"],
        }
