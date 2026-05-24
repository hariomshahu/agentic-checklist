"""Async MCP client wrapper for Composio-hosted MCP servers.

Reaches out to a Composio Tool Router MCP endpoint (the URL + headers are
minted by :mod:`app.composio_session` via the Composio Python SDK) over
Streamable HTTP. Mirrors the shape of :class:`app.mcp_client.NotionMCPClient`
so the agent can treat the two providers symmetrically.
"""
from __future__ import annotations

import logging
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from .mcp_client import FetchedPage  # reuse the provider-agnostic shape

logger = logging.getLogger(__name__)

# `GOOGLEDOCS_GET_DOCUMENT_PLAINTEXT` returns a clean text rendering and is
# preferred when available. `GOOGLEDOCS_GET_DOCUMENT_BY_ID` returns the full
# Google Docs JSON structure and is the documented fallback.
FETCH_TOOL_CANDIDATES = (
    "GOOGLEDOCS_GET_DOCUMENT_PLAINTEXT",
    "GOOGLEDOCS_GET_DOCUMENT_BY_ID",
)
FETCH_ARG_CANDIDATES = ("id", "documentId", "document_id", "url")

DOC_ID_RE = re.compile(r"/document/d/([a-zA-Z0-9_-]+)")


def extract_document_id(url_or_id: str) -> str:
    """Pull a Google Docs document id out of a URL or accept a raw id."""
    candidate = (url_or_id or "").strip()
    match = DOC_ID_RE.search(candidate)
    if match:
        return match.group(1)
    return candidate


class ComposioMCPError(RuntimeError):
    """Generic Composio-MCP-layer error."""


class ComposioNotConnectedError(ComposioMCPError):
    """Composio has no active Google account for this user_id."""


@dataclass
class _Discovered:
    tool_name: str
    arg_name: str


class ComposioMCPClient:
    """Connects to a Composio-minted MCP endpoint.

    The caller (typically :func:`app.composio_session.open_mcp_client`) is
    responsible for minting ``mcp_url`` and ``headers`` via the Composio SDK
    before constructing this client - we never build the URL ourselves.
    """

    def __init__(self, *, mcp_url: str, headers: dict[str, str]) -> None:
        if not mcp_url:
            raise ComposioMCPError("Empty MCP URL.")
        self._mcp_url = mcp_url
        self._headers = dict(headers or {})
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._discovered: _Discovered | None = None

    async def __aenter__(self) -> "ComposioMCPClient":
        try:
            cm = streamablehttp_client(self._mcp_url, headers=self._auth_headers())
            read, write, _get_session_id = await self._stack.enter_async_context(cm)
            session = await self._stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._session = session
            logger.info("Connected to Composio MCP via Streamable HTTP")
            # Discovery must live inside the same try so that any failure
            # tears down the inner streamablehttp task group. Leaking it
            # corrupts anyio's cancel-scope stack on the current task and
            # causes a "cancel scope isn't the current task's current cancel
            # scope" error during the *outer* MCP's teardown.
            await self._discover_fetch_tool()
        except BaseException:
            await self._stack.aclose()
            raise
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self._stack.aclose()
        self._session = None

    @property
    def session(self) -> ClientSession:
        if self._session is None:
            raise RuntimeError("ComposioMCPClient must be used inside `async with`.")
        return self._session

    def _auth_headers(self) -> dict[str, str]:
        # Use whatever the SDK gave us (already includes x-api-key).
        merged = {
            "User-Agent": "AgenticChecklistEvaluator/0.3",
        }
        merged.update(self._headers)
        return merged

    async def _discover_fetch_tool(self) -> None:
        resp = await self.session.list_tools()
        by_name = {t.name: t for t in resp.tools}
        logger.info("Composio MCP advertised tools: %s", ", ".join(by_name))
        for name in FETCH_TOOL_CANDIDATES:
            if name in by_name:
                self._discovered = _Discovered(
                    tool_name=name,
                    arg_name=self._infer_arg_name(by_name[name].inputSchema),
                )
                logger.info(
                    "Using Composio MCP tool %r with argument %r",
                    self._discovered.tool_name,
                    self._discovered.arg_name,
                )
                return
        # Fallback: any GOOGLEDOCS_*_GET_DOCUMENT* tool.
        for name, tool in by_name.items():
            upper = name.upper()
            if upper.startswith("GOOGLEDOCS") and "GET_DOCUMENT" in upper:
                self._discovered = _Discovered(
                    tool_name=name,
                    arg_name=self._infer_arg_name(tool.inputSchema),
                )
                logger.info(
                    "Using Composio MCP tool %r (fallback) with argument %r",
                    self._discovered.tool_name,
                    self._discovered.arg_name,
                )
                return
        raise ComposioMCPError(
            "Composio MCP did not expose a Google Docs fetch tool. "
            f"Available: {sorted(by_name)}"
        )

    @staticmethod
    def _infer_arg_name(schema: dict[str, Any] | None) -> str:
        props = (schema or {}).get("properties") or {}
        for cand in FETCH_ARG_CANDIDATES:
            if cand in props:
                return cand
        return next(iter(props), "id")

    async def fetch_doc(self, url: str) -> FetchedPage:
        if self._discovered is None:
            raise ComposioMCPError("fetch tool not discovered yet.")
        arg_name = self._discovered.arg_name
        # The Composio `id` arg accepts URLs directly, but extracting the id
        # ourselves is safe for both candidates and the fallback path.
        value = extract_document_id(url) if arg_name != "url" else url
        args = {arg_name: value}
        result = await self.session.call_tool(self._discovered.tool_name, args)
        text = _content_to_text(result.content) or ""

        # Composio tools return HTTP 200 with the MCP-level isError flag false
        # even when the underlying Google Docs call fails - the failure is in
        # the JSON body (`{"successful": false, "error": "..."}`). Detect it
        # here so the agent gets a hard failure instead of feeding the error
        # text back to the LLM (which then loops trying URL variants).
        upstream_error = _extract_upstream_error(text)
        if result.isError or upstream_error:
            err = upstream_error or text or "Unknown MCP error"
            raise ComposioMCPError(f"Composio MCP fetch failed for {url}: {err}")

        title = _first_heading(text) or "(untitled)"
        return FetchedPage(url=url, title=title, markdown=text)


def _content_to_text(content: list[Any]) -> str:
    parts: list[str] = []
    for item in content or []:
        text = getattr(item, "text", None)
        if text is None and isinstance(item, dict):
            text = item.get("text")
        if text:
            parts.append(text)
    return "\n".join(parts)


def _extract_upstream_error(text: str) -> str | None:
    """Pull the upstream error string from a Composio tool response body.

    Composio tools wrap real success/failure in a JSON envelope:
        {"successful": false, "data": {"error": "..."}, "error": "..."}
    or
        {"successful": true, "data": {...}}

    Returns the error string if the envelope indicates failure, else None.
    """
    import json  # local import - this is on the unhappy path
    stripped = text.strip()
    if not stripped or stripped[0] not in "{[":
        return None
    try:
        payload = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("successful") is False:
        return (
            payload.get("error")
            or (payload.get("data") or {}).get("error")
            or "Composio tool returned successful=false"
        )
    return None


def _first_heading(markdown: str) -> str | None:
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("# ").strip() or None
        if stripped:
            return stripped[:120]
    return None
