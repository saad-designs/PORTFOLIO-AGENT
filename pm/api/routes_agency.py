"""Agency: the CEO's briefings, worker reports, the knowledge base, and the org chart."""
from __future__ import annotations

import hashlib
import time

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from pm.api.common import SYMBOL_RE, AppDeps, get_deps, require_login, respond

router = APIRouter(dependencies=[Depends(require_login)])

# The org chart. "stage" is the build step that brings an agent to life; live agents have a job.
AGENTS = [
    {"id": "news", "title": "News agent", "does": "Local and international business news, per holding",
     "stage": 2, "job": "agent_news"},
    {"id": "business", "title": "Business agent", "does": "Company results, reports and trends",
     "stage": 3, "job": "agent_business"},
    {"id": "email", "title": "Email agent", "does": "KTrade notes, notices and PDFs from Gmail",
     "stage": 3, "job": "agent_email"},
    {"id": "social", "title": "Social agent",
     "does": "YouTube: ARN Securities, Abdul Rehman Najam, Meeshal Khan, Investkaar, Sarmaaya",
     "stage": 4, "job": "agent_social"},
    {"id": "whatsapp", "title": "WhatsApp agent", "does": "Two-way chat; forward posts to it",
     "stage": 5, "job": "agent_whatsapp"},
    {"id": "manual", "title": "You", "does": "Notes and links you add here", "stage": 1, "job": None},
]


def _need(repo):
    if repo is None:
        raise HTTPException(status_code=503, detail="agency storage not configured")
    return repo


@router.get("/api/agency")
async def agency(deps: AppDeps = Depends(get_deps)):
    r = deps.repos
    stats = await _need(r.reports).stats()
    latest = await _need(r.briefings).recent(1)
    jobs = await r.runs.latest_per_job()
    registered = {s.name for s in deps.runner.specs()}
    agents = []
    for a in AGENTS:
        live = a["job"] is None or a["job"] in registered
        s = stats.get(a["id"], {})
        agents.append({**a, "live": live, "reports_total": s.get("total", 0),
                       "reports_24h": s.get("last_24h", 0), "unseen": s.get("unseen", 0),
                       "last_report_at": s.get("last_at"),
                       "last_run": jobs.get(a["job"]) if a["job"] else None})
    know = await _need(r.knowledge).list(active_only=True, limit=1000)
    return respond({"ceo": {"last_run": jobs.get("ceo_briefing"),
                            "briefing": latest[0] if latest else None,
                            "unseen_reports": sum(x["unseen"] for x in agents),
                            "lessons": len(know)},
                    "agents": agents})


@router.get("/api/briefings")
async def briefings(limit: int = Query(10, ge=1, le=50), deps: AppDeps = Depends(get_deps)):
    return respond({"briefings": await _need(deps.repos.briefings).recent(limit)})


@router.get("/api/reports")
async def reports(agent: str | None = Query(None, max_length=20),
                  limit: int = Query(50, ge=1, le=200), deps: AppDeps = Depends(get_deps)):
    return respond({"reports": await _need(deps.repos.reports).recent(agent, limit)})


class NoteIn(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    summary: str = Field(default="", max_length=2000)
    url: str | None = Field(default=None, max_length=1000, pattern=r"^https?://")
    symbols: list[str] = Field(default_factory=list, max_length=20)
    importance: int = Field(default=3, ge=1, le=5)


@router.post("/api/reports")
async def add_note(body: NoteIn, deps: AppDeps = Depends(get_deps)):
    """The owner files a report by hand (a tip, a link, a thought); the CEO reads it next run."""
    symbols = list(dict.fromkeys(s.strip().upper() for s in body.symbols if s.strip()))
    bad = [s for s in symbols if not SYMBOL_RE.match(s)]
    if bad:
        raise HTTPException(status_code=422, detail=f"invalid symbols: {', '.join(bad)}")
    key = "manual:" + hashlib.sha256(f"{body.title}|{body.url}|{time.time_ns()}".encode()).hexdigest()[:24]
    rid = await _need(deps.repos.reports).add("manual", body.title.strip(), body.summary.strip(), key,
                                              url=body.url, symbols=symbols,
                                              importance=body.importance)
    return respond({"id": rid}, status_code=201)


@router.get("/api/knowledge")
async def knowledge(deps: AppDeps = Depends(get_deps)):
    return respond({"knowledge": await _need(deps.repos.knowledge).list()})


class KnowledgePatch(BaseModel):
    active: bool | None = None
    content: str | None = Field(default=None, min_length=1, max_length=2000)


@router.patch("/api/knowledge/{kid}")
async def patch_knowledge(kid: int, body: KnowledgePatch, deps: AppDeps = Depends(get_deps)):
    if not await _need(deps.repos.knowledge).update(kid, active=body.active, content=body.content):
        raise HTTPException(status_code=404, detail=f"lesson {kid} does not exist")
    return respond({"ok": True})


@router.delete("/api/knowledge/{kid}")
async def delete_knowledge(kid: int, deps: AppDeps = Depends(get_deps)):
    if not await _need(deps.repos.knowledge).delete(kid):
        raise HTTPException(status_code=404, detail=f"lesson {kid} does not exist")
    return respond({"ok": True})
