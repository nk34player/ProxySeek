"""Local OpenAI Responses API server for using proxyseek from Codex."""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse, StreamingResponse

from proxyseek.config import get_settings
from proxyseek.exceptions import (
    AccountSuspendedError,
    AuthenticationError,
    DeepSeekError,
    RateLimitError,
)
from proxyseek.server.dependencies import get_session_manager
from proxyseek.server.openai_compat.protocol import (
    MODEL_ALIAS_MAP,
    SUPPORTED_MODELS,
    build_responses_payload,
    compact_responses_payload,
    estimate_tokens,
    protocol_error_body,
    requests_web_search,
    responses_compaction_prompt,
    responses_planner_prompt,
    responses_sse_chunks,
)
from proxyseek.server.session_manager import SessionManager

logger = logging.getLogger(__name__)


def _collect_reply(manager: SessionManager, prompt: str, body: dict[str, Any]) -> str:
    session = manager.create_session()
    raw_model = str(body.get("model", "gpt-5.5"))
    resolved_model = MODEL_ALIAS_MAP.get(raw_model, "deepseek-chat")
    text_parts: list[str] = []
    for chunk in manager.send_message(
        session,
        prompt,
        thinking_enabled=resolved_model == "deepseek-expert",
        search_enabled=requests_web_search(body.get("tools")),
    ):
        if chunk.get("type") == "text" and chunk.get("content"):
            text_parts.append(str(chunk["content"]))
        if chunk.get("finish_reason") == "stop":
            break
    return "".join(text_parts)


def list_models() -> dict[str, Any]:
    created = 0
    return {
        "object": "list",
        "data": [
            {"id": model, "object": "model", "created": created, "owned_by": "proxyseek"}
            for model in SUPPORTED_MODELS
        ],
    }


def create_response(
    body: dict[str, Any],
    manager: SessionManager = Depends(get_session_manager),
):
    try:
        raw_model = str(body.get("model", "gpt-5.5"))
        if raw_model not in SUPPORTED_MODELS:
            return JSONResponse(
                status_code=404,
                content={
                    "error": {
                        "message": f"Unknown model: {raw_model}",
                        "type": "invalid_request_error",
                    }
                },
            )
        prompt = responses_planner_prompt(body, code_root=os.getcwd())
        reply = _collect_reply(manager, prompt, body)
        response, item = build_responses_payload(
            reply,
            raw_model,
            estimate_tokens(prompt),
            estimate_tokens(reply),
            body.get("tools"),
        )
        if body.get("stream") is True:
            return StreamingResponse(
                iter(responses_sse_chunks(response, item)),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
            )
        return response
    except AccountSuspendedError as error:
        logger.warning("Account suspended: %s", error)
        reply = str(error)
        response, item = build_responses_payload(
            reply,
            raw_model,
            estimate_tokens(prompt),
            estimate_tokens(reply),
            body.get("tools"),
        )
        if body.get("stream") is True:
            return StreamingResponse(
                iter(responses_sse_chunks(response, item)),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
            )
        return response
    except DeepSeekError as error:
        logger.warning("Codex Responses request failed: %s", error)
        status_code = 401 if isinstance(error, AuthenticationError) else 400
        if isinstance(error, RateLimitError):
            status_code = 429
        return JSONResponse(status_code=status_code, content=protocol_error_body(error))
    except Exception as error:
        logger.exception("Codex Responses request failed")
        return JSONResponse(status_code=500, content=protocol_error_body(error))


def compact_response(
    body: dict[str, Any],
    manager: SessionManager = Depends(get_session_manager),
):
    try:
        prompt = responses_compaction_prompt(body)
        reply = _collect_reply(manager, prompt, {**body, "tools": []})
        metadata = body.get("client_metadata")
        turn_key = metadata.get("turn_id") if isinstance(metadata, dict) else None
        return compact_responses_payload(reply, turn_key if isinstance(turn_key, str) else None)
    except DeepSeekError as error:
        logger.warning("Codex compaction request failed: %s", error)
        status_code = 403 if isinstance(error, AccountSuspendedError) else 400
        return JSONResponse(status_code=status_code, content=protocol_error_body(error))
    except Exception as error:
        logger.exception("Codex compaction request failed")
        return JSONResponse(status_code=500, content=protocol_error_body(error))


def create_app() -> FastAPI:
    app = FastAPI(
        title="proxyseek Codex Compatibility Server",
        description="OpenAI Responses API translation layer for the Codex CLI and desktop app",
        version="1.0.0",
    )
    app.add_api_route("/v1/models", list_models, methods=["GET"])
    app.add_api_route("/v1/responses", create_response, methods=["POST"])
    app.add_api_route("/v1/responses/compact", compact_response, methods=["POST"])
    return app


app = create_app()


def main() -> None:
    import uvicorn

    settings = get_settings()
    try:
        uvicorn.run(app, host="127.0.0.1", port=settings.codex_compat_port)
    except KeyboardInterrupt:
        print("\nCodex compatibility server stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
