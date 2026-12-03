"""Pydantic schemas for CarCam API requests, responses, and AI structured output."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AnalysisStatus = Literal["created", "uploading", "processing", "done", "failed"]
MediaType = Literal["photo", "video"]


class CreateAnalysisRequest(BaseModel):
    """Optional vehicle details and description when creating an analysis."""

    vehicle_year: int | None = Field(default=None, ge=1900, le=2100)
    vehicle_make: str | None = Field(default=None, max_length=80)
    vehicle_model: str | None = Field(default=None, max_length=80)
    user_description: str | None = Field(default=None, max_length=1000)


class CreateAnalysisResponse(BaseModel):
    """201 Created response for POST /v1/analysis."""

    analysisId: str
    status: Literal["created"]
    media_upload_url: str
    process_url: str
    results_url: str


class UploadMediaResponse(BaseModel):
    """201 Created response for POST /v1/analysis/:analysisId/media."""

    analysisId: str
    media_id: str
    media_type: MediaType
    status: Literal["uploading"]
    media_count: int


class ProcessAnalysisResponse(BaseModel):
    """202 Accepted response for POST /v1/analysis/:analysisId/process."""

    analysisId: str
    status: Literal["processing"]
    results_url: str


class VehicleInfo(BaseModel):
    """Normalized vehicle metadata included in completed analysis output."""

    year: int | None = None
    make: str | None = None
    model: str | None = None


class Observation(BaseModel):
    """Single visible damage or symptom observation."""

    area: str = Field(..., min_length=1)
    issue: str = Field(..., min_length=1)
    confidence: Literal["low", "medium", "high"]


class NextStep(BaseModel):
    """Recommended user action with priority."""

    priority: Literal["low", "normal", "high", "urgent"]
    action: str = Field(..., min_length=1)
    reason: str | None = None


class RepairEstimate(BaseModel):
    """Rough repair cost range with assumptions (Spec Section 6)."""

    currency: str = Field(default="USD", min_length=3, max_length=3)
    low: int | None = Field(default=None, ge=0)
    high: int | None = Field(default=None, ge=0)
    estimate_type: Literal["rough_range", "insufficient_evidence"] = "rough_range"
    assumptions: list[str] = Field(default_factory=list)


class AnalysisResultPayload(BaseModel):
    """Structured output contract produced by the AI analyzer and stored in result_json."""

    vehicle: VehicleInfo
    observations: list[Observation]
    recommended_next_steps: list[NextStep]
    repair_estimate: RepairEstimate
    limitations: list[str]


class AnalysisResultsResponse(BaseModel):
    """Response for GET /v1/analysis/:analysisId/results across all states."""

    model_config = ConfigDict(extra="allow")

    analysisId: str
    status: AnalysisStatus
    error: str | None = None
    vehicle: VehicleInfo | None = None
    observations: list[Observation] | None = None
    recommended_next_steps: list[NextStep] | None = None
    repair_estimate: RepairEstimate | None = None
    limitations: list[str] | None = None


class HealthResponse(BaseModel):
    """Service health response."""

    status: Literal["ok"]
    gemini_enabled: bool
    auth_required: bool


class ErrorResponse(BaseModel):
    """Standard error envelope."""

    error: str
    detail: str


class MediaRecord(BaseModel):
    """Internal representation of a stored media item."""

    media_id: str
    analysis_id: str
    media_type: MediaType
    mime_type: str
    file_size_bytes: int
    duration_seconds: float | None = None
    storage_path: str
    created_at: datetime


class AnalysisRecord(BaseModel):
    """Internal representation of an analysis record."""

    analysis_id: str
    user_id: str | None = None
    vehicle_year: int | None = None
    vehicle_make: str | None = None
    vehicle_model: str | None = None
    user_description: str | None = None
    status: AnalysisStatus
    error_message: str | None = None
    result_json: AnalysisResultPayload | None = None
    created_at: datetime
    updated_at: datetime
