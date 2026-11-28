"""Gemini-compatible API routes."""

from __future__ import annotations

import hashlib
import re

from fastapi import APIRouter, Depends, HTTPException, Request

from aistudio_api.api.response_models import (
    GeminiCountTokensResponse,
    GeminiCreateDecisionResponse,
    GeminiGenerateContentResponse,
)
from aistudio_api.api.state import runtime_state
from aistudio_api.application.account_orchestrator import AffinityRequest
from aistudio_api.application.api_service_gemini import (
    handle_gemini_count_tokens,
    handle_gemini_decisions,
    handle_gemini_generate_content,
)
from aistudio_api.application.session_affinity import SessionBindings, text_history
from aistudio_api.infrastructure.gateway.client import AIStudioClient
from aistudio_api.infrastructure.utils.logger import get_logger

from .dependencies import _extract_request_token, get_client
from .schemas import (
    GeminiCountTokensRequest,
    GeminiCreateDecisionRequest,
    GeminiGenerateContentRequest,
)

logger = get_logger("routes.gemini")
router = APIRouter()
_SESSION_ID = re.compile(r"[A-Za-z0-9._-]{1,128}")


def get_affinity(
    request: Request, req: GeminiGenerateContentRequest
) -> AffinityRequest | None:
    values = request.headers.getlist("x-session-id")
    if values and (len(values) != 1 or not _SESSION_ID.fullmatch(values[0])):
        raise HTTPException(
            400,
            detail="Invalid X-Session-ID (1-128 letters, digits, dots, underscores or hyphens).",
        )
    token = _extract_request_token(request) or ""
    scope = hashlib.sha256(token.encode("utf-8")).hexdigest()
    if values:
        return AffinityRequest((scope, values[0]))
    if runtime_state.account_service is None or not isinstance(
        getattr(runtime_state.rotator, "session_bindings", None), SessionBindings
    ):
        return None
    return AffinityRequest(None, scope=scope, history=text_history(req))


@router.post(
    "/v1beta/{model_path:path}:generateContent",
    response_model=GeminiGenerateContentResponse,
)
async def generate_content(
    model_path: str,
    req: GeminiGenerateContentRequest,
    request: Request,
    client: AIStudioClient = Depends(get_client),
):
    logger.debug("收到 generateContent 请求: model=%s", model_path)
    return await handle_gemini_generate_content(
        model_path, req, client, stream=False, affinity=get_affinity(request, req)
    )


@router.post("/v1beta/{model_path:path}:streamGenerateContent")
async def stream_generate_content(
    model_path: str,
    req: GeminiGenerateContentRequest,
    request: Request,
    client: AIStudioClient = Depends(get_client),
):
    logger.debug("收到 streamGenerateContent 请求: model=%s", model_path)
    return await handle_gemini_generate_content(
        model_path, req, client, stream=True, affinity=get_affinity(request, req)
    )


@router.post(
    "/v1beta/{model_path:path}:countTokens",
    response_model=GeminiCountTokensResponse,
)
async def count_tokens(
    model_path: str,
    req: GeminiCountTokensRequest,
    client: AIStudioClient = Depends(get_client),
):
    logger.debug("收到 countTokens 请求: model=%s", model_path)
    return await handle_gemini_count_tokens(model_path, req, client)


@router.post(
    "/v1beta/decisions",
    response_model=GeminiCreateDecisionResponse,
)
async def create_decision(
    req: GeminiCreateDecisionRequest,
    client: AIStudioClient = Depends(get_client),
):
    logger.debug("收到 decisions 请求: model=%s", req.model)
    return await handle_gemini_decisions(req, client)
