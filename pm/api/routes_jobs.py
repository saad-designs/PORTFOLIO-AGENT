"""Jobs: list with latest run and next run time, run now, run details."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from pm.api.common import AppDeps, get_deps, require_login, respond
from pm.store.db import DatabaseUnavailable

router = APIRouter(dependencies=[Depends(require_login)])


def _spec_names(deps: AppDeps) -> set[str]:
    return {s.name for s in deps.runner.specs()}


def _next_run(deps: AppDeps, name: str):
    if deps.scheduler is None:
        return None
    job = deps.scheduler.get_job(name)
    return getattr(job, "next_run_time", None) if job is not None else None


@router.get("/api/jobs")
async def list_jobs(deps: AppDeps = Depends(get_deps)):
    data_status, data_error = "ok", None
    try:
        latest = await deps.repos.runs.latest_per_job()
    except DatabaseUnavailable as e:
        latest, data_status, data_error = {}, "unavailable", str(e)
    jobs = [{
        "name": s.name,
        "title": s.title,
        "description": s.description,
        "cron": s.cron,
        "latest": latest.get(s.name),
        "next_run_time": _next_run(deps, s.name),
    } for s in deps.runner.specs()]
    return respond({"jobs": jobs, "data_status": data_status, "data_error": data_error})


@router.post("/api/jobs/{name}/run")
async def run_job(name: str, deps: AppDeps = Depends(get_deps)):
    if name not in _spec_names(deps):
        raise HTTPException(status_code=404, detail=f"unknown job {name!r}")
    run_id = await deps.runner.start(name, "manual")
    return respond({"run_id": run_id})


@router.get("/api/runs/{run_id}")
async def get_run(run_id: int, deps: AppDeps = Depends(get_deps)):
    run = await deps.repos.runs.get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"run {run_id} does not exist")
    return respond(run)


@router.get("/api/jobs/{name}/runs")
async def job_runs(name: str, limit: int = Query(20, ge=1, le=200),
                   deps: AppDeps = Depends(get_deps)):
    if name not in _spec_names(deps):
        raise HTTPException(status_code=404, detail=f"unknown job {name!r}")
    return respond({"runs": await deps.repos.runs.recent(job=name, limit=limit)})
