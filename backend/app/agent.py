
from __future__ import annotations

import json
import logging
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from openai import AsyncOpenAI

from .config import settings
from .notion_session import open_mcp_client
from .prompts import SYSTEM_PROMPT, build_user_prompt
from .schemas import EvaluationResult

logger = logging.getLogger(__name__)

MAX_TOOL_ITERATIONS = 6

FETCH_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "fetch_notion_document",
        "description": (
            "Fetch the full content of a Notion page given its URL. "
            "Returns the page title and a markdown rendering of its content. "
            "Call this once per URL the user attached, before evaluating."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "A notion.so page URL or 32-char page id.",
                },
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
}


@dataclass
class AgentRun:
    result: EvaluationResult
    fetched_documents: list[str] = field(default_factory=list)


@asynccontextmanager
async def _maybe_open_notion(needed: bool) -> AsyncIterator[Any | None]:
    """Open an MCP session only if the user attached at least one URL."""
    if not needed:
        yield None
        return
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(open_mcp_client())
        yield client


async def run_agent(task_description: str, document_urls: list[str]) -> AgentRun:
    """Run the full agent loop and return the structured evaluation."""
    if not settings.openai_api_key:
        raise RuntimeError("OPENAI_API_KEY is not configured.")

    openai = AsyncOpenAI(api_key=settings.openai_api_key)
    fetched: list[str] = []

    async with _maybe_open_notion(needed=bool(document_urls)) as notion:

        async def call_fetch_tool(raw_args: str) -> str:
            try:
                args = json.loads(raw_args or "{}")
            except json.JSONDecodeError as e:
                return json.dumps({"error": f"invalid tool arguments: {e}"})
            url = args.get("url")
            if not url:
                return json.dumps({"error": "missing required argument: url"})
            if notion is None:
                return json.dumps({"error": "Notion is not connected; cannot fetch."})
            try:
                page = await notion.fetch_page(url)
            except Exception as exc:  # noqa: BLE001
                logger.exception("fetch_page failed for %s", url)
                return json.dumps({"error": str(exc), "url": url})
            fetched.append(url)
            return json.dumps(
                {
                    "url": url,
                    "title": page.title,
                    "markdown": page.markdown,
                }
            )

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": build_user_prompt(task_description, document_urls)},
        ]

        for iteration in range(MAX_TOOL_ITERATIONS):
            response = await openai.chat.completions.create(
                model=settings.openai_model,
                messages=messages,
                tools=[FETCH_TOOL_SCHEMA],
                tool_choice="auto",
                temperature=0.1,
            )
            choice = response.choices[0]
            msg = choice.message

            assistant_msg: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
            if msg.tool_calls:
                assistant_msg["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in msg.tool_calls
                ]
            messages.append(assistant_msg)

            if not msg.tool_calls:
                logger.info("Tool phase finished after %d iteration(s).", iteration + 1)
                break

            for tool_call in msg.tool_calls:
                if tool_call.function.name != "fetch_notion_document":
                    tool_output = json.dumps(
                        {"error": f"unknown tool: {tool_call.function.name}"}
                    )
                else:
                    tool_output = await call_fetch_tool(tool_call.function.arguments)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": tool_output,
                    }
                )
        else:
            logger.warning(
                "Hit MAX_TOOL_ITERATIONS=%d before the model finished tool calls.",
                MAX_TOOL_ITERATIONS,
            )

        messages.append(
            {
                "role": "user",
                "content": (
                    "Now produce the final EvaluationResult in the required JSON "
                    "schema. Use only the information from the task description "
                    "and the documents you fetched."
                ),
            }
        )

        parsed = await openai.beta.chat.completions.parse(
            model=settings.openai_model,
            messages=messages,
            response_format=EvaluationResult,
            temperature=0.1,
        )
        result = parsed.choices[0].message.parsed
        if result is None:
            raise RuntimeError("OpenAI returned no parsed EvaluationResult.")

    return AgentRun(result=result, fetched_documents=fetched)
