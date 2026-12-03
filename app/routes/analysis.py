"""API routes implementing CarCam Specification v1.1 Section 5."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Body, Depends, File, Path, Request, UploadFile, status

from app.schemas.analysis import (
    AnalysisResultsResponse,
    CreateAnalysisRequest,
    CreateAnalysisResponse,
    ErrorResponse,
    ProcessAnalysisResponse,
    UploadMediaResponse,
)
from app.security.auth import get_current_user_id
from app.security.rate_limit import SlidingWindowRateLimiter, extract_client_key
from app.services.pipeline import AnalysisService

router = APIRouter(prefix="/v1", tags=["Analysis"])


def get_analysis_service(request: Request) -> AnalysisService:
    return request.app.state.analysis_service


async def enforce_rate_limit(
    request: Request, user_id: str | None = Depends(get_current_user_id)
) -> None:
    limiter: SlidingWindowRateLimiter = request.app.state.rate_limiter
    key = extract_client_key(request, user_id)
    await limiter.check(key)


@router.post(
    "/analysis",
    response_model=CreateAnalysisResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new analysis resource",
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
    dependencies=[Depends(enforce_rate_limit)],
)
async def create_analysis(
    payload: CreateAnalysisRequest | None = Body(default=None),
    user_id: str | None = Depends(get_current_user_id),
    service: AnalysisService = Depends(get_analysis_service),
) -> CreateAnalysisResponse:
    """Create an upload-ready analysis record and return its analysisId."""
    return await service.create_analysis(payload, user_id=user_id)


@router.post(
    "/analysis/{analysisId}/media",
    response_model=UploadMediaResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a single photo or video to an analysis",
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        413: {"model": ErrorResponse},
        415: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
    dependencies=[Depends(enforce_rate_limit)],
)
async def upload_analysis_media(
    analysisId: str = Path(..., description="Analysis identifier returned by POST /v1/analysis"),
    file: UploadFile = File(..., description="Single vehicle photo or video file"),
    user_id: str | None = Depends(get_current_user_id),
    service: AnalysisService = Depends(get_analysis_service),
) -> UploadMediaResponse:
    """Validate and store a single photo or video; callable multiple times before /process."""
    return await service.upload_media(analysisId, file, user_id=user_id)


@router.post(
    "/analysis/{analysisId}/process",
    response_model=ProcessAnalysisResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Stop uploads and start AI processing",
    responses={
        400: {"model": ErrorResponse},
        401: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
    dependencies=[Depends(enforce_rate_limit)],
)
async def process_analysis(
    background_tasks: BackgroundTasks,
    analysisId: str = Path(..., description="Analysis identifier"),
    user_id: str | None = Depends(get_current_user_id),
    service: AnalysisService = Depends(get_analysis_service),
) -> ProcessAnalysisResponse:
    """Lock media uploads, trigger async processing, and return 202 Accepted."""
    return await service.start_processing(
        analysisId, background_tasks, user_id=user_id
    )


@router.get(
    "/analysis/{analysisId}/results",
    response_model=AnalysisResultsResponse,
    response_model_exclude_none=True,
    status_code=status.HTTP_200_OK,
    summary="Retrieve analysis status and results",
    responses={
        401: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        429: {"model": ErrorResponse},
    },
    dependencies=[Depends(enforce_rate_limit)],
)
async def get_analysis_results(
    analysisId: str = Path(..., description="Analysis identifier"),
    user_id: str | None = Depends(get_current_user_id),
    service: AnalysisService = Depends(get_analysis_service),
) -> AnalysisResultsResponse:
    """Poll current status (processing, done, or failed) and retrieve completed results."""
    return await service.get_results(analysisId, user_id=user_id)
