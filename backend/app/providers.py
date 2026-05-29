"""Per-URL provider classification.

Kept tiny and dependency-free so both ``main.py`` (precheck) and the agent
loop (tool routing) can import it without circular issues.
"""
from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

Provider = Literal["notion", "google", "unknown"]


def provider_for(url: str) -> Provider:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return "unknown"
    # Notion has rotated through several user-visible hosts:
    #   - notion.so     (legacy primary; still widely shared)
    #   - notion.site   (public sites)
    #   - notion.com    (new primary; the new app uses app.notion.com)
    if (
        host.endswith("notion.so")
        or host.endswith("notion.site")
        or host.endswith("notion.com")
    ):
        return "notion"
    if host == "docs.google.com" or host.endswith(".docs.google.com"):
        return "google"
    return "unknown"


def classify(urls: list[str]) -> dict[Provider, list[str]]:
    buckets: dict[Provider, list[str]] = {"notion": [], "google": [], "unknown": []}
    for u in urls:
        buckets[provider_for(u)].append(u)
    return buckets
