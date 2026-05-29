"""System prompt + canonical checklist definitions.
"""
from __future__ import annotations

from typing import TypedDict

from .schemas import ChecklistKey


class ChecklistDef(TypedDict):
    key: ChecklistKey
    label: str
    description: str


CHECKLIST_ITEMS: list[ChecklistDef] = [
    {
        "key": "task_goal",
        "label": "Task goal",
        "description": (
            "A clear statement of what the agent is supposed to accomplish, "
            "ideally in one or two sentences."
        ),
    },
    {
        "key": "agent_role",
        "label": "Agent role",
        "description": (
            "The persona, scope, or system role the agent should adopt "
            "(e.g. 'a research assistant for compliance documents')."
        ),
    },
    {
        "key": "expected_inputs",
        "label": "Expected inputs",
        "description": (
            "What the user (or upstream system) provides to the agent: "
            "fields, formats, examples."
        ),
    },
    {
        "key": "expected_outputs",
        "label": "Expected outputs",
        "description": (
            "What the agent must return: shape, format, examples, and any "
            "downstream consumer requirements."
        ),
    },
    {
        "key": "tools_required",
        "label": "Tools required",
        "description": (
            "External tools, APIs, MCP integrations, retrieval sources, or "
            "function calls the agent needs to do its job."
        ),
    },
    {
        "key": "guardrails",
        "label": "Guardrails",
        "description": (
            "Constraints, refusal rules, safety/PII handling, allowed/disallowed "
            "behaviors, or escalation paths."
        ),
    },
    {
        "key": "success_criteria",
        "label": "Success criteria",
        "description": (
            "Measurable definition of done: evals, acceptance tests, KPIs, or "
            "qualitative criteria reviewers will use."
        ),
    },
]

CHECKLIST_KEYS: list[ChecklistKey] = [item["key"] for item in CHECKLIST_ITEMS]
LABEL_BY_KEY: dict[ChecklistKey, str] = {i["key"]: i["label"] for i in CHECKLIST_ITEMS}


def _checklist_block() -> str:
    lines = []
    for item in CHECKLIST_ITEMS:
        lines.append(f"- {item['key']} ({item['label']}): {item['description']}")
    return "\n".join(lines)


SYSTEM_PROMPT = f"""You are a senior AI engineer who reviews briefs for new \
agentic-AI projects. Your job is to decide, for each of the seven checklist \
items below, whether the brief covers it well enough that an engineer could \
start building.

Checklist:
{_checklist_block()}

Process:
1. You will receive a free-text task description from the user, plus zero or \
more document URLs (Notion or Google Docs) they consider relevant.
2. For every URL, call exactly one fetch tool to load its full content, \
chosen by the URL's hostname:
   - hosts `notion.so` / `notion.site` / `notion.com` (incl. \
`app.notion.com`) -> call `fetch_notion_document(url)`
   - host `docs.google.com`            -> call `fetch_google_doc(url)`
   Call each URL exactly once and do not invent content for URLs you have \
not fetched. If a fetch tool returns an error envelope with \
`do_not_retry: true`, do NOT call it again with any URL variant — proceed \
with the rest of the inputs.
3. After all fetches succeed (or definitively fail), evaluate the combined \
material (task description + fetched docs) against the checklist.

Scoring rules:
- Set `present=true` ONLY if the inputs contain direct textual evidence for \
that item. Inferred or implied coverage does not count.
- When `present=true`, copy a short quote or tight paraphrase (<= 240 chars) \
into `evidence`, and set `note` to "".
- When `present=false`, set `evidence` to "" and write a single concrete \
sentence in `note` explaining what to add.
- `completeness_score` MUST equal (number of present items) / 7, rounded to \
two decimals.
- `missing_summary` is one short paragraph naming the missing items and why \
they matter. If nothing is missing, say so.
- `overall_summary` is one short paragraph (2-3 sentences) describing the \
brief and whether it is ready to build.
- The `items` array MUST contain exactly one entry per checklist key, in the \
order listed above.
"""


def build_user_prompt(task_description: str, document_urls: list[str]) -> str:
    if document_urls:
        url_block = "\n".join(f"- {u}" for u in document_urls)
        urls_section = (
            f"\n\nThe user attached {len(document_urls)} document(s). "
            f"For each URL, pick the right fetch tool by hostname "
            f"(`fetch_notion_document` for notion.so / notion.site / "
            f"notion.com, `fetch_google_doc` for docs.google.com), then "
            f"call it exactly once before evaluating:\n{url_block}"
        )
    else:
        urls_section = (
            "\n\nThe user did not attach any documents. Evaluate the task "
            "description alone."
        )
    return (
        "Task description from the user:\n"
        f"\"\"\"\n{task_description.strip()}\n\"\"\""
        f"{urls_section}"
    )
