"""Pydantic models shared by the API and the agent.

The `EvaluationResult` model is also used as the OpenAI structured-output
response_format, which is why every field is required and uses simple types.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl

ChecklistKey = Literal[
    "task_goal",
    "agent_role",
    "expected_inputs",
    "expected_outputs",
    "tools_required",
    "guardrails",
    "success_criteria",
]


class EvaluateRequest(BaseModel):
    task_description: str = Field(
        ...,
        min_length=1,
        description="Free-text description of the agent task the user wants to build.",
    )
    document_urls: list[HttpUrl] = Field(
        default_factory=list,
        description=(
            "One or more document URLs that supplement the task description. "
            "Notion pages (notion.so / notion.site) and Google Docs "
            "(docs.google.com) are supported."
        ),
    )


class ChecklistItem(BaseModel):
    """One row of the evaluation checklist."""

    # `extra="forbid"` makes Pydantic emit `additionalProperties: false` in
    # the JSON schema, which OpenAI's strict structured-output mode requires.
    model_config = ConfigDict(extra="forbid")

    key: ChecklistKey
    label: str = Field(..., description="Human-readable name of the checklist item.")
    present: bool = Field(
        ...,
        description="True only if there is direct textual evidence in the inputs.",
    )
    evidence: str = Field(
        ...,
        description=(
            "Short quote or paraphrase from the inputs supporting `present=true`. "
            "Empty string when the item is missing."
        ),
    )
    note: str = Field(
        ...,
        description=(
            "When the item is missing, a one-sentence description of what to add. "
            "Empty string when the item is present."
        ),
    )


class EvaluationResult(BaseModel):
    """Top-level checklist evaluation returned to the UI."""

    model_config = ConfigDict(extra="forbid")

    items: list[ChecklistItem] = Field(
        ...,
        description="Always exactly one entry per checklist key, in the canonical order.",
    )
    completeness_score: float = Field(
        ...,
        ge=0.0,
        le=1.0,
        description="Fraction of checklist items present (0.0 - 1.0).",
    )
    missing_summary: str = Field(
        ...,
        description="One short paragraph naming what is missing and why it matters.",
    )
    overall_summary: str = Field(
        ...,
        description="One short paragraph describing the brief and its readiness.",
    )


class EvaluateResponse(BaseModel):
    """Wrapper returned by the API;"""

    result: EvaluationResult
    fetched_documents: list[str] = Field(
        default_factory=list,
        description="URLs of documents the agent successfully fetched.",
    )
    # we can add more future metadata here if needed
