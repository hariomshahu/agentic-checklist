"""Async client wrapper around Notion's hosted MCP server.

Connects to ``https://mcp.notion.com/mcp`` over Streamable HTTP (SSE fallback)
authenticated with an OAuth bearer token.
"""
from __future__ import annotations

import logging
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass
from typing import Any

from mcp import ClientSession
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamablehttp_client

logger = logging.getLogger(__name__)

UUID_RE = re.compile(
    r"([0-9a-fA-F]{32}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
)

FETCH_TOOL_CANDIDATES = (
    "fetch",
    "notion-fetch",
    "notion-fetch-page",
    "API-retrieve-a-page",
)
FETCH_ARG_CANDIDATES = ("id", "url", "page_id", "pageId", "uri", "resource")


def extract_page_id(url_or_id: str) -> str:
    """Pull a Notion page id out of a URL or accept a raw id.

    Kept around for diagnostics and unit tests; the hosted ``fetch`` tool
    accepts URLs directly so we usually don't need to extract.
    """
    candidate = (url_or_id or "").strip()
    match = UUID_RE.search(candidate)
    if not match:
        raise ValueError(f"Could not find a Notion page id in: {url_or_id!r}")
    raw = match.group(1).replace("-", "")
    return f"{raw[0:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:32]}"


@dataclass
class FetchedPage:
    url: str
    title: str
    markdown: str


class NotionMCPError(RuntimeError):
    """Generic MCP-layer error."""


class NotConnectedError(NotionMCPError):
    """No OAuth tokens available; the user must connect first."""


class NotionMCPClient:
    """Connects to the hosted Notion MCP server with a bearer token."""

    def __init__(self, mcp_url: str, access_token: str) -> None:
        if not access_token:
            raise NotConnectedError("No Notion access token; connect via OAuth first.")
        self._mcp_url = mcp_url
        self._token = access_token
        self._stack = AsyncExitStack()
        self._session: ClientSession | None = None
        self._fetch_tool_name: str | None = None
        self._fetch_arg_name: str = "id"

    async def __aenter__(self) -> "NotionMCPClient":
        try:
            await self._open_streamable()
        except Exception as primary_exc:  # noqa: BLE001
            logger.warning(
                "Streamable HTTP transport failed (%s); falling back to SSE.",
                primary_exc,
            )
            await self._stack.aclose()
            self._stack = AsyncExitStack()
            try:
                await self._open_sse()
            except Exception as sse_exc:  # noqa: BLE001
                await self._stack.aclose()
                raise NotionMCPError(
                    f"Could not connect to Notion MCP. "
                    f"Streamable HTTP error: {primary_exc!s}. SSE error: {sse_exc!s}"
                ) from sse_exc
        # Discovery must live in a guarded block so that any failure tears
        # down the streamablehttp/sse task group. Leaking it corrupts
        # anyio's cancel-scope stack on the current task.
        try:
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
            raise RuntimeError("NotionMCPClient must be used inside `async with`.")
        return self._session

    # ---- transports ------------------------------------------------------

    async def _open_streamable(self) -> None:
        cm = streamablehttp_client(
            self._mcp_url,
            headers=self._auth_headers(),
        )
        read, write, _get_session_id = await self._stack.enter_async_context(cm)
        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        self._session = session
        logger.info("Connected to Notion MCP via Streamable HTTP at %s", self._mcp_url)

    async def _open_sse(self) -> None:
        sse_url = self._sse_url_from(self._mcp_url)
        cm = sse_client(sse_url, headers=self._auth_headers())
        read, write = await self._stack.enter_async_context(cm)
        session = await self._stack.enter_async_context(ClientSession(read, write))
        await session.initialize()
        self._session = session
        logger.info("Connected to Notion MCP via SSE at %s", sse_url)

    @staticmethod
    def _sse_url_from(streamable_url: str) -> str:
        # "https://mcp.notion.com/mcp" -> "https://mcp.notion.com/sse"
        if streamable_url.endswith("/mcp"):
            return streamable_url[: -len("/mcp")] + "/sse"
        return streamable_url + "/sse"

    def _auth_headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "User-Agent": "AgenticChecklistEvaluator/0.1",
        }

    # ---- tool discovery + fetch -----------------------------------------

    async def _discover_fetch_tool(self) -> None:
        resp = await self.session.list_tools()
        by_name = {t.name: t for t in resp.tools}
        logger.info("Notion MCP advertised tools: %s", ", ".join(by_name))
        for name in FETCH_TOOL_CANDIDATES:
            if name in by_name:
                self._fetch_tool_name = name
                self._fetch_arg_name = self._infer_arg_name(by_name[name].inputSchema)
                logger.info(
                    "Using Notion MCP tool %r with argument %r",
                    name,
                    self._fetch_arg_name,
                )
                return
        # Fallback: any tool whose name *contains* "fetch".
        for name, tool in by_name.items():
            if "fetch" in name.lower():
                self._fetch_tool_name = name
                self._fetch_arg_name = self._infer_arg_name(tool.inputSchema)
                logger.info(
                    "Using Notion MCP tool %r (fallback match) with argument %r",
                    name,
                    self._fetch_arg_name,
                )
                return
        raise NotionMCPError(
            f"Notion MCP did not expose a fetch-like tool. "
            f"Available: {sorted(by_name)}"
        )

    @staticmethod
    def _infer_arg_name(schema: dict[str, Any] | None) -> str:
        props = (schema or {}).get("properties") or {}
        for cand in FETCH_ARG_CANDIDATES:
            if cand in props:
                return cand
        return next(iter(props), "id")

    async def fetch_page(self, url: str) -> FetchedPage:
        if not self._fetch_tool_name:
            raise NotionMCPError("fetch tool not discovered yet.")
        # Notion's hosted MCP `fetch` tool advertises its first arg as `id`
        # and historically accepted both raw page ids and `notion.so` URLs.
        # The new `app.notion.com/p/<title>-<id>` short-link format is NOT
        # always handled by the tool — extracting the 32-char hex id up front
        # normalizes every URL shape (notion.so, notion.site, notion.com,
        # app.notion.com) to the same canonical input. We only do this when
        # the discovered arg name suggests an id field; tools whose first arg
        # is `url`/`uri` get the original URL as-is.
        arg_value = url
        if self._fetch_arg_name in ("id", "page_id", "pageId"):
            try:
                arg_value = extract_page_id(url)
            except ValueError:
                # No 32-char hex in the URL — fall back to the raw URL and
                # let the MCP server decide how to interpret it.
                arg_value = url
        args = {self._fetch_arg_name: arg_value}
        result = await self.session.call_tool(self._fetch_tool_name, args)
        if result.isError:
            text = _content_to_text(result.content) or "Unknown MCP error"
            raise NotionMCPError(f"Notion MCP fetch failed for {url}: {text}")
        text = _content_to_text(result.content) or ""
        title = _first_heading(text) or "(untitled)"
        return FetchedPage(url=url, title=title, markdown=text)


# ---- helpers ----------------------------------------------------------------

def _content_to_text(content: list[Any]) -> str:
    parts: list[str] = []
    for item in content or []:
        text = getattr(item, "text", None)
        if text is None and isinstance(item, dict):
            text = item.get("text")
        if text:
            parts.append(text)
    return "\n".join(parts)


def _first_heading(markdown: str) -> str | None:
    for line in markdown.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("# ").strip() or None
        if stripped:
            return stripped[:120]
    return None
