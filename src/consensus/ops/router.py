"""ops HTTP operations (contracts/openapi.yaml x-module: ops). Mounted by consensus.api.app under /api/v1."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response
from sse_starlette.sse import EventSourceResponse

from consensus.core import api_models
from consensus.core.auth import CurrentUser, current_user_sse, require_role
from consensus.core.pagination import PageParams, page_params
from consensus.ops import service

router = APIRouter()


@router.get("/healthz", response_model=api_models.Health)
def healthz(response: Response) -> api_models.Health:
    result = service.health()
    if not result.ok:
        response.status_code = 503
    return result


@router.get("/jobs", response_model=api_models.JobPage)
def list_jobs(
    status: str | None = Query(None),
    kind: str | None = Query(None),
    paging: PageParams = Depends(page_params),
    _: CurrentUser = Depends(require_role("admin")),
) -> api_models.JobPage:
    data = service.list_jobs(status, kind, paging.page, paging.size)
    return api_models.JobPage(
        items=[api_models.Job(**item) for item in data["items"]],
        total=data["total"],
        page=data["page"],
        size=data["size"],
    )


@router.post("/jobs", response_model=api_models.Job, status_code=202)
def create_job(
    body: api_models.JobCreate, user: CurrentUser = Depends(require_role("admin"))
) -> api_models.Job:
    return api_models.Job(**service.create_job(body.kind.root, body.params, user.id))


@router.get("/jobs/{job_id}", response_model=api_models.Job)
def get_job(
    job_id: int, user: CurrentUser = Depends(require_role("analyst", "pm", "admin"))
) -> api_models.Job:
    return api_models.Job(**service.get_job(job_id, user))


@router.post("/jobs/{job_id}/retry", response_model=api_models.Job, status_code=202)
def retry_job(job_id: int, _: CurrentUser = Depends(require_role("admin"))) -> api_models.Job:
    return api_models.Job(**service.retry_job(job_id))


@router.post("/jobs/{job_id}/cancel", response_model=api_models.Job)
def cancel_job(job_id: int, _: CurrentUser = Depends(require_role("admin"))) -> api_models.Job:
    return api_models.Job(**service.cancel_job(job_id))


@router.get("/jobs/{job_id}/events")
def job_events(job_id: int, user: CurrentUser = Depends(current_user_sse)) -> EventSourceResponse:
    service.get_job(job_id, user)
    return EventSourceResponse(service.job_event_stream(job_id), sep="\n", ping=15)


@router.get("/admin/storage", response_model=api_models.StorageUsage)
def get_storage_usage(_: CurrentUser = Depends(require_role("admin"))) -> api_models.StorageUsage:
    return service.storage_usage()


@router.get("/admin/unmapped-ratings", response_model=list[api_models.UnmappedRating])
def list_unmapped_ratings(
    _: CurrentUser = Depends(require_role("admin")),
) -> list[api_models.UnmappedRating]:
    return service.unmapped_ratings()
