"""FastAPI entry point for the agentic checklist evaluator."""
from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, RedirectResponse

from . import composio_session, notion_session, oauth
from .agent_langchain import run_agent
from .composio_client import ComposioNotConnectedError
from .composio_session import ComposioAPIError, ComposioConfigError
from .config import settings
from .mcp_client import NotConnectedError
from .providers import classify
from .schemas import EvaluateRequest, EvaluateResponse

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("agentic_checklist")

app = FastAPI(
    title="Agentic Checklist Evaluator",
    version="0.3.0",
    description=(
        "Evaluates an agentic-AI task brief against a 7-point readiness "
        "checklist using an OpenAI tool-calling agent + the hosted Notion "
        "MCP server (OAuth + PKCE) and Composio's hosted Google Docs MCP."
    ),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ---------- health -----------------------------------------------------------

@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    try:
        google_status = await composio_session.status()
    except Exception as exc:  # noqa: BLE001
        google_status = {"connected": False, "error": str(exc)}
    return {
        "ok": True,
        "model": settings.openai_model,
        "openai_configured": bool(settings.openai_api_key),
        "notion_mcp_url": settings.notion_mcp_url,
        "notion": notion_session.status(),
        "composio_configured": settings.composio_configured,
        "google": google_status,
    }


# ---------- evaluate ---------------------------------------------------------

@app.post("/evaluate", response_model=EvaluateResponse)
async def evaluate(req: EvaluateRequest) -> EvaluateResponse:
    if not settings.openai_api_key:
        raise HTTPException(status_code=500, detail="OPENAI_API_KEY is not configured.")

    urls = [str(u) for u in req.document_urls]
    buckets = classify(urls)

    if buckets["unknown"]:
        raise HTTPException(
            status_code=400,
            detail=(
                "Unsupported document URL(s). Only notion.so / notion.site / "
                "notion.com (incl. app.notion.com) and docs.google.com URLs "
                f"are supported. Got: {buckets['unknown']}"
            ),
        )
    if buckets["notion"] and not notion_session.status()["connected"]:
        raise HTTPException(
            status_code=401,
            detail="Notion is not connected. Connect via /oauth/notion/login first.",
        )
    if buckets["google"]:
        try:
            google_status = await composio_session.status()
        except ComposioAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        if not google_status["connected"]:
            raise HTTPException(
                status_code=401,
                detail=(
                    "Google Docs is not connected. "
                    "Connect via /oauth/google/login first."
                ),
            )

    logger.info(
        "Evaluating brief: %d chars, %d url(s) (notion=%d, google=%d)",
        len(req.task_description),
        len(urls),
        len(buckets["notion"]),
        len(buckets["google"]),
    )

    try:
        run = await run_agent(req.task_description, urls)
    except (NotConnectedError, ComposioNotConnectedError) as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except RuntimeError as exc:
        logger.exception("Agent run failed (MCP/upstream).")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected agent error.")
        raise HTTPException(status_code=500, detail=f"Agent error: {exc}") from exc

    return EvaluateResponse(
        result=run.result,
        fetched_documents=run.fetched_documents,
    )


# ---------- Notion OAuth -----------------------------------------------------

@app.get("/oauth/notion/status")
async def notion_status() -> dict[str, Any]:
    return notion_session.status()


@app.post("/oauth/notion/disconnect")
async def notion_disconnect() -> dict[str, bool]:
    notion_session.disconnect()
    return {"ok": True}


@app.get("/oauth/notion/login")
async def notion_login() -> RedirectResponse:
    """Kick off the OAuth flow; redirects the browser to Notion's consent page."""
    try:
        url = await notion_session.start_login()
    except oauth.OAuthError as exc:
        logger.exception("OAuth login failed during discovery/registration.")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return RedirectResponse(url, status_code=307)


@app.get("/oauth/notion/callback", response_class=HTMLResponse)
async def notion_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
) -> Any:
    """Notion redirects here with ?code=...&state=... after consent."""
    if error:
        return _callback_html(
            ok=False,
            message=f"Notion returned error: {error} — {error_description or ''}",
        )
    if not code or not state:
        return _callback_html(ok=False, message="Missing code or state.")
    try:
        await notion_session.complete_callback(code, state)
    except oauth.OAuthError as exc:
        logger.exception("OAuth callback failed.")
        return _callback_html(ok=False, message=str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected OAuth callback error.")
        return _callback_html(ok=False, message=f"Unexpected error: {exc}")
    return RedirectResponse(settings.frontend_return_url, status_code=302)


# ---------- Google OAuth (via Composio) --------------------------------------

@app.get("/oauth/google/status")
async def google_status() -> dict[str, Any]:
    try:
        return await composio_session.status()
    except ComposioAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/oauth/google/disconnect")
async def google_disconnect() -> dict[str, bool]:
    try:
        await composio_session.disconnect()
    except ComposioAPIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"ok": True}


@app.get("/oauth/google/login")
async def google_login() -> RedirectResponse:
    """Redirect the browser to Composio's hosted Google consent page."""
    try:
        url = await composio_session.start_login()
    except ComposioConfigError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except ComposioAPIError as exc:
        logger.exception("Composio link request failed.")
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return RedirectResponse(url, status_code=307)


def _callback_html(*, ok: bool, message: str) -> HTMLResponse:
    status = "Connected" if ok else "Connection failed"
    return HTMLResponse(
        f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{status}</title>
<style>body{{font-family:-apple-system,sans-serif;max-width:560px;margin:80px auto;padding:0 20px;color:#111}}</style>
</head><body>
<h1>{status}</h1>
<p>{message}</p>
<p><a href="{settings.frontend_origin}">Return to the app</a></p>
</body></html>""",
        status_code=200 if ok else 400,
    )
