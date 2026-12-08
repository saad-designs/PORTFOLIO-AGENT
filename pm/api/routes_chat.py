"""Brain chat over the deterministic portfolio context bundle."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from pm.api.common import AppDeps, get_deps, require_login, respond
from pm.api.routes_portfolio import portfolio_view
from pm.brain.chat import build_context
from pm.llm.router import LLMUnavailable
from pm.store.db import DatabaseUnavailable

router = APIRouter(dependencies=[Depends(require_login)])


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)


@router.post("/api/chat")
async def chat(body: ChatIn, deps: AppDeps = Depends(get_deps)):
    view = await portfolio_view(deps)
    try:
        jobs = await deps.repos.runs.latest_per_job()
    except DatabaseUnavailable:
        jobs = {}
    context = build_context(view, {"prices": deps.engine.health(), "jobs": jobs}, deps.clock())
    try:
        answer = await deps.brain.answer(body.question.strip(), context)
    except LLMUnavailable:
        return JSONResponse({"detail": "AI temporarily unavailable"}, status_code=503)
    return respond(answer)


@router.get("/api/chat")
async def chat_history(limit: int = Query(50, ge=1, le=200),
                       deps: AppDeps = Depends(get_deps)):
    return respond({"messages": await deps.repos.chats.recent(limit)})
