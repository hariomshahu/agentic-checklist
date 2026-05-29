"""Extra dependencies (not in the `requirements.txt`):
    pip install -r requirements-langchain.txt

teested with:
    langchain >= 1.3
    langchain-core >= 1.4
    langchain-openai >= 1.2
"""
from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import AsyncIterator

from langchain.agents import create_agent
from langchain.agents.structured_output import ProviderStrategy  # pyright: ignore[reportMissingImports]
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field

from . import composio_session, notion_session
from .composio_client import ComposioMCPClient
from .config import settings
from .mcp_client import NotionMCPClient
from .prompts import SYSTEM_PROMPT, build_user_prompt
from .providers import classify
from .schemas import EvaluationResult

logger = logging.getLogger(__name__)

# LangChain 1.x ``create_agent`` runs as a LangGraph state machine.
# Each transition (model -> tools, tools -> model, model -> structured_response,
# etc.) counts toward ``recursion_limit``. With ``ProviderStrategy(strict=True)``
# the structured-output node may also retry on validation failure, and the
# LLM occasionally re-fetches a URL with cosmetic variants (``?tab=t.0``,
# ``?usp=sharing``) before the give-up cache kicks in. 14 was too tight in
# practice — bumping to 40 keeps a comfortable margin (~12 tool iterations)
# while still bounding runaway loops.
RECURSION_LIMIT = 40


@dataclass
class AgentRun:
    result: EvaluationResult
    fetched_documents: list[str] = field(default_factory=list)


class _FetchInput(BaseModel):
    """Input schema for the LangChain tools (one shape for both providers)."""

    url: str = Field(
        ...,
        description=(
            "A full document URL (notion.so / notion.site / notion.com / "
            "docs.google.com)."
        ),
    )


@dataclass
class _OpenedClients:
    notion: NotionMCPClient | None = None
    google: ComposioMCPClient | None = None


@asynccontextmanager
async def _maybe_open_clients(urls: list[str]) -> AsyncIterator[_OpenedClients]:
    """Open each MCP only if at least one URL targets that provider.

    Uses *nested* ``async with`` blocks rather than an ``AsyncExitStack`` on
    purpose. Each MCP transport (``mcp.client.streamable_http``) opens an
    ``anyio.create_task_group()`` internally, which registers a cancel scope
    on the current task. ``anyio`` strictly enforces LIFO exit of cancel
    scopes within a single task. Stacking two of them in the same
    ``AsyncExitStack`` causes the cleanup callbacks to run in callback order
    rather than the lexically-nested order anyio expects, and any in-flight
    cancellation during teardown surfaces as::

        RuntimeError: Attempted to exit a cancel scope that isn't the
        current tasks's current cancel scope

    Direct ``async with`` nesting lets the Python compiler emit teardown in
    the exact order anyio wants.
    """
    buckets = classify(urls)
    needs_notion = bool(buckets["notion"])
    needs_google = bool(buckets["google"])

    opened = _OpenedClients()
    if needs_notion and needs_google:
        async with notion_session.open_mcp_client() as n:
            async with composio_session.open_mcp_client() as g:
                opened.notion = n
                opened.google = g
                yield opened
    elif needs_notion:
        async with notion_session.open_mcp_client() as n:
            opened.notion = n
            yield opened
    elif needs_google:
        async with composio_session.open_mcp_client() as g:
            opened.google = g
            yield opened
    else:
        yield opened


async def run_agent(task_description: str, document_urls: list[str]) -> AgentRun:
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured.")

    llm = ChatOpenAI(
        model=settings.openai_model,
        api_key=settings.openai_api_key,
        temperature=0.1,
    )
    fetched: list[str] = []

    async with _maybe_open_clients(document_urls) as opened:

        # tracking URLs that already failed so retries are returned cheaply with
        # a definitive "give up" instruction. 
        failed: dict[str, str] = {}

        def _give_up(url: str, reason: str) -> str:
            failed[url] = reason
            return json.dumps(
                {
                    "error": reason,
                    "url": url,
                    "do_not_retry": True,
                    "instruction": (
                        "Do not call this tool again for this URL or any "
                        "variant of it (?tab=, ?usp=, bare id, etc.). "
                        "Proceed with the remaining URLs and evaluate the "
                        "brief using whatever you have."
                    ),
                }
            )

        def _check_already_failed(url: str) -> str | None:
            # Match exact URL or any URL sharing the same path stem.
            from urllib.parse import urlparse
            target = urlparse(url).path.rstrip("/").lower()
            for prior_url, reason in failed.items():
                if urlparse(prior_url).path.rstrip("/").lower() == target:
                    return _give_up(url, f"Previously failed: {reason}")
            return None

        async def _fetch_notion_document(url: str) -> str:
            if opened.notion is None:
                return _give_up(url, "Notion is not connected; cannot fetch.")
            if (cached := _check_already_failed(url)) is not None:
                return cached
            try:
                page = await opened.notion.fetch_page(url)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Notion fetch_page failed for %s", url)
                return _give_up(url, f"Notion fetch failed: {exc}")
            fetched.append(url)
            return json.dumps(
                {"url": url, "title": page.title, "markdown": page.markdown}
            )

        async def _fetch_google_doc(url: str) -> str:
            if opened.google is None:
                return _give_up(url, "Google Docs is not connected via Composio.")
            if (cached := _check_already_failed(url)) is not None:
                return cached
            try:
                page = await opened.google.fetch_doc(url)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Composio fetch_doc failed for %s", url)
                return _give_up(url, f"Google Docs fetch failed: {exc}")
            fetched.append(url)
            return json.dumps(
                {"url": url, "title": page.title, "markdown": page.markdown}
            )

        notion_tool = StructuredTool.from_function(
            coroutine=_fetch_notion_document,
            name="fetch_notion_document",
            description=(
                "Fetch the full content of a Notion page given its URL. "
                "Use ONLY for URLs whose host is notion.so, notion.site, "
                "notion.com, or app.notion.com. Returns the page title and "
                "a markdown rendering of its content."
            ),
            args_schema=_FetchInput,
        )

        google_tool = StructuredTool.from_function(
            coroutine=_fetch_google_doc,
            name="fetch_google_doc",
            description=(
                "Fetch the full content of a Google Doc given its URL. "
                "Use ONLY for URLs whose host is docs.google.com. "
                "Returns the doc title and a plain-text/markdown rendering."
            ),
            args_schema=_FetchInput,
        )

        agent = create_agent(
            model=llm,
            tools=[notion_tool, google_tool],
            system_prompt=SYSTEM_PROMPT,
            response_format=ProviderStrategy(EvaluationResult, strict=True),
        )

        user_prompt = build_user_prompt(task_description, document_urls)
        # ainvoke() instead of invoke() to scale with number of users.
        graph_result = await agent.ainvoke(
            {"messages": [{"role": "user", "content": user_prompt}]},
            config={"recursion_limit": RECURSION_LIMIT},
        )

        result = graph_result.get("structured_response")
        if not isinstance(result, EvaluationResult):
            # if a runtime returns a dict, coerce.
            if result is None:
                raise RuntimeError("LangChain agent returned no structured_response.")
            result = EvaluationResult.model_validate(result)

    return AgentRun(result=result, fetched_documents=fetched)
