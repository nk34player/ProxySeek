"""Local OpenAI-compatible Responses and Chat Completions server."""

from __future__ import annotations

import logging
import os
import sys
from collections.abc import Mapping
from typing import Any

from fastapi import Depends, FastAPI, Request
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
    build_chat_completions_payload,
    build_responses_payload,
    chat_completions_planner_prompt,
    chat_completions_sse_chunks,
    codex_conversation_key,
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


def _collect_reply(
    manager: SessionManager,
    prompt: str,
    body: dict[str, Any],
    *,
    namespace: str = "response",
    request_headers: Mapping[str, str] | None = None,
    thinking_enabled: bool | None = None,
) -> tuple[str, str]:
    # The namespace is part of the persisted key: Codex Responses sessions
    # use ``response`` while OpenCode Chat Completions sessions use
    # ``chat-completion``. They can therefore share chat_sessions.json without
    # colliding even if both clients happen to send the same raw identifier.
    conversation_key = codex_conversation_key(
        body,
        code_root=os.getcwd(),
        request_headers=request_headers,
    )
    namespaced_key = f"{namespace}:{conversation_key}" if conversation_key else None
    session = manager.get_or_create_session(namespaced_key)
    raw_model = str(body.get("model", "gpt-5.5"))
    resolved_model = MODEL_ALIAS_MAP.get(raw_model, "deepseek-chat")
    text_parts: list[str] = []
    thinking_parts: list[str] = []
    expose_thinking = (
        resolved_model == "deepseek-expert" if thinking_enabled is None else thinking_enabled
    )
    for chunk in manager.send_message(
        session,
        prompt,
        thinking_enabled=expose_thinking,
        search_enabled=requests_web_search(body.get("tools")),
    ):
        if chunk.get("type") == "text" and chunk.get("content"):
            text_parts.append(str(chunk["content"]))
        elif chunk.get("type") == "thinking" and chunk.get("content"):
            thinking_parts.append(str(chunk["content"]))
        if chunk.get("finish_reason") == "stop":
            break
    return "".join(text_parts), "".join(thinking_parts)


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
    *,
    request_headers: Mapping[str, str] | None = None,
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
        reply, _ = _collect_reply(manager, prompt, body, request_headers=request_headers)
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


def create_chat_completion(
    body: dict[str, Any],
    manager: SessionManager = Depends(get_session_manager),
    *,
    request_headers: Mapping[str, str] | None = None,
):
    raw_model = str(body.get("model", "gpt-5.5"))
    prompt = ""
    try:
        if raw_model not in SUPPORTED_MODELS:
            return JSONResponse(
                status_code=404,
                content={
                    "error": {"message": f"Unknown model: {raw_model}", "type": "invalid_request_error"}
                },
            )
        prompt = chat_completions_planner_prompt(body, code_root=os.getcwd())
        reply, reasoning = _collect_reply(
            manager,
            prompt,
            body,
            namespace="chat-completion",
            request_headers=request_headers,
            thinking_enabled=True,
        )
        response = build_chat_completions_payload(
            reply,
            raw_model,
            estimate_tokens(prompt),
            estimate_tokens(reply) + estimate_tokens(reasoning),
            body.get("tools"),
            reasoning=reasoning,
        )
        if body.get("stream") is True:
            stream_options = body.get("stream_options")
            include_usage = isinstance(stream_options, dict) and stream_options.get("include_usage") is True
            return StreamingResponse(
                iter(chat_completions_sse_chunks(response, include_usage=include_usage)),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
            )
        return response
    except AccountSuspendedError as error:
        logger.warning("Account suspended: %s", error)
        reply = str(error)
        response = build_chat_completions_payload(
            reply,
            raw_model,
            estimate_tokens(prompt),
            estimate_tokens(reply),
            body.get("tools"),
        )
        if body.get("stream") is True:
            return StreamingResponse(
                iter(chat_completions_sse_chunks(response)),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
            )
        return response
    except DeepSeekError as error:
        logger.warning("Chat Completions request failed: %s", error)
        status_code = 401 if isinstance(error, AuthenticationError) else 400
        if isinstance(error, RateLimitError):
            status_code = 429
        return JSONResponse(status_code=status_code, content=protocol_error_body(error))
    except Exception as error:
        logger.exception("Chat Completions request failed")
        return JSONResponse(status_code=500, content=protocol_error_body(error))


def compact_response(
    body: dict[str, Any],
    manager: SessionManager = Depends(get_session_manager),
    *,
    request_headers: Mapping[str, str] | None = None,
):
    try:
        prompt = responses_compaction_prompt(body)
        reply, _ = _collect_reply(
            manager,
            prompt,
            {**body, "tools": []},
            namespace="compaction",
            request_headers=request_headers,
        )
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
        title="proxyseek OpenAI Compatibility Server",
        description="OpenAI Responses and Chat Completions translation layer for Codex and OpenCode",
        version="1.0.0",
    )
    def responses_route(
        body: dict[str, Any],
        request: Request,
        manager: SessionManager = Depends(get_session_manager),
    ):
        return create_response(body, manager=manager, request_headers=request.headers)

    def compact_route(
        body: dict[str, Any],
        request: Request,
        manager: SessionManager = Depends(get_session_manager),
    ):
        return compact_response(body, manager=manager, request_headers=request.headers)

    def chat_completions_route(
        body: dict[str, Any],
        request: Request,
        manager: SessionManager = Depends(get_session_manager),
    ):
        return create_chat_completion(body, manager=manager, request_headers=request.headers)

    app.add_api_route("/v1/models", list_models, methods=["GET"])
    app.add_api_route("/v1/responses", responses_route, methods=["POST"])
    app.add_api_route("/v1/responses/compact", compact_route, methods=["POST"])
    app.add_api_route("/v1/chat/completions", chat_completions_route, methods=["POST"])
    return app


app = create_app()


def main() -> None:
    import uvicorn

    settings = get_settings()
    try:
        uvicorn.run(app, host="127.0.0.1", port=settings.codex_compat_port)
    except KeyboardInterrupt:
        print("\nOpenAI compatibility server stopped.")
        sys.exit(0)


if __name__ == "__main__":
    main()
