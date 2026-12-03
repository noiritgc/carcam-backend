"""Google Gemini vision analyzer (disabled by default until GEMINI_ENABLED=true)."""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from app.schemas.analysis import AnalysisRecord, AnalysisResultPayload


class AIAnalysisError(Exception):
    """Base error for AI analysis failures."""


class GeminiDisabledError(AIAnalysisError):
    """Raised when GEMINI_ENABLED is false."""


class AIAnalyzer(Protocol):
    """Contract for multimodal vehicle damage analysis providers."""

    async def analyze(
        self, *, analysis: AnalysisRecord, image_bytes_list: list[bytes]
    ) -> AnalysisResultPayload: ...


def build_analysis_prompt(analysis: AnalysisRecord) -> str:
    """Build prompt enforcing Spec Section 6 output and uncertainty rules."""
    vehicle_lines = [
        f"- Year: {analysis.vehicle_year if analysis.vehicle_year is not None else 'Not provided'}",
        f"- Make: {analysis.vehicle_make or 'Not provided'}",
        f"- Model: {analysis.vehicle_model or 'Not provided'}",
        f"- User description: {analysis.user_description or 'Not provided'}",
    ]
    vehicle_context = "\n".join(vehicle_lines)

    return (
        "You are an automotive visual damage inspection assistant for CarCam.\n"
        "Analyze the attached vehicle photos and/or extracted video frames together with the user context.\n\n"
        "User-provided context:\n"
        f"{vehicle_context}\n\n"
        "Strict requirements:\n"
        "1. Vehicle information: Use user-provided year/make/model where available. Do NOT confidently guess "
        "an exact make or model from unclear media; leave unknown fields null.\n"
        "2. Visible observations: Identify the affected area and describe only what can reasonably be seen, "
        "with confidence ('low', 'medium', or 'high').\n"
        "3. Severity/priority: Indicate urgency ('low', 'normal', 'high', or 'urgent') and explicitly flag "
        "any safety-critical concerns for professional inspection.\n"
        "4. Next steps: Provide clear, actionable recommendations (e.g., inspect, stop driving, obtain a shop estimate, monitor).\n"
        "5. Repair estimate: Provide a low-to-high USD range ('rough_range') with explicit assumptions. "
        "Do NOT give a single falsely precise quote.\n"
        "6. Insufficient evidence: If the images/frames are blurry, dark, incomplete, or insufficient to estimate cost, "
        "set estimate_type to 'insufficient_evidence', set low/high to null, and clearly explain the gaps in limitations.\n"
    )


class GeminiAIAnalyzer:
    """Google Gemini multimodal analyzer using the official google-genai SDK."""

    def __init__(
        self,
        *,
        enabled: bool,
        api_key: str | None,
        model: str = "gemini-2.5-flash",
        client: Any | None = None,
    ) -> None:
        self._enabled = enabled
        self._api_key = api_key
        self._model = model
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise AIAnalysisError(
                "GEMINI_API_KEY is not configured. Set GEMINI_API_KEY in environment variables."
            )
        from google import genai

        self._client = genai.Client(api_key=self._api_key)
        return self._client

    def _invoke_sync(
        self, *, analysis: AnalysisRecord, image_bytes_list: list[bytes]
    ) -> AnalysisResultPayload:
        from google.genai import types

        client = self._get_client()
        prompt = build_analysis_prompt(analysis)
        contents: list[Any] = [prompt]
        for img_bytes in image_bytes_list:
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg"))

        response = client.models.generate_content(
            model=self._model,
            contents=contents,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=AnalysisResultPayload,
                temperature=0.2,
            ),
        )

        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, AnalysisResultPayload):
            return parsed
        if parsed is not None:
            return AnalysisResultPayload.model_validate(parsed)

        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise AIAnalysisError("Gemini returned an empty response.")
        return AnalysisResultPayload.model_validate_json(raw_text)

    async def analyze(
        self, *, analysis: AnalysisRecord, image_bytes_list: list[bytes]
    ) -> AnalysisResultPayload:
        if not self._enabled:
            raise GeminiDisabledError(
                "Google Gemini AI analysis is currently disabled (GEMINI_ENABLED=false). "
                "Set GEMINI_ENABLED=true and configure GEMINI_API_KEY to enable processing."
            )
        if not image_bytes_list:
            raise AIAnalysisError("No visual frames or photos were extracted for analysis.")

        try:
            return await asyncio.to_thread(
                self._invoke_sync, analysis=analysis, image_bytes_list=image_bytes_list
            )
        except AIAnalysisError:
            raise
        except Exception as exc:
            raise AIAnalysisError(f"Gemini analysis request failed: {exc}") from exc
