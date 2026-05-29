"""Wrapper around the Composio Python SDK for the Google Docs toolkit.

Composio hosts the Google OAuth flow on its side - we never see Google
credentials or tokens. Our responsibilities are:

* asking Composio to create a "connect link (checkout-style authorization redirect link, a one-time link that the user can use to grant access to their Google Docs)" 
  for the user and forwarding the returned ``redirect_url`` to the browser;
* listing whether the user has an ACTIVE connected account for the googledocs
  auth config (drives the UI status pill);
* deleting the connected account on disconnect;
* minting a Tool Router session on demand to get an MCP URL + headers, which
  is then handed to :class:`ComposioMCPClient`.

The SDK is synchronous; we wrap calls in :func:`asyncio.to_thread` to avoid
blocking the event loop.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from composio import Composio

from .composio_client import ComposioMCPClient, ComposioNotConnectedError
from .config import settings

logger = logging.getLogger(__name__)

ACTIVE_STATUSES = {"ACTIVE"}
PENDING_STATUSES = {"INITIALIZING", "INITIATED"}
TOOLKIT_SLUG = "googledocs"


class ComposioConfigError(RuntimeError):
    """Raised when required Composio settings are missing."""


class ComposioAPIError(RuntimeError):
    """Raised for Composio SDK / REST failures."""


def _require_configured() -> None:
    if not settings.composio_configured:
        raise ComposioConfigError(
            "Composio is not configured. Set COMPOSIO_API_KEY and "
            "COMPOSIO_GOOGLEDOCS_AUTH_CONFIG_ID."
        )


def _sdk() -> Composio:
    return Composio(api_key=settings.composio_api_key)


# ---------- public flow API --------------------------------------------------

async def status() -> dict[str, Any]:
    """Return a Notion-shaped status payload so the UI can be symmetrical."""
    if not settings.composio_configured:
        return {
            "connected": False,
            "expires_at": None,
            "has_refresh_token": False,
            "configured": False,
        }
    try:
        accounts = await _list_active_connections()
    except Exception as exc:  # noqa: BLE001
        raise ComposioAPIError(f"Composio status check failed: {exc}") from exc
    return {
        "connected": bool(accounts),
        "expires_at": None,  # Composio manages refresh transparently.
        "has_refresh_token": bool(accounts),  # opaque to us; True when ACTIVE.
        "configured": True,
    }


async def start_login() -> str:
    """Create a Composio connect link for Google Docs; return the redirect URL."""
    _require_configured()

    def _link() -> str:
        sdk = _sdk()
        request = sdk.connected_accounts.link(
            user_id=settings.composio_user_id,
            auth_config_id=settings.composio_googledocs_auth_config_id,
            callback_url=settings.frontend_google_return_url,
        )
        if not request.redirect_url:
            raise ComposioAPIError("Composio link response missing redirect_url")
        return request.redirect_url

    try:
        return await asyncio.to_thread(_link)
    except ComposioAPIError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ComposioAPIError(f"Composio link failed: {exc}") from exc


async def disconnect() -> None:
    """Delete every active/pending connected account for this user/auth config."""
    if not settings.composio_configured:
        return
    try:
        accounts = await _list_active_connections(include_pending=True)
    except Exception as exc:  # noqa: BLE001
        raise ComposioAPIError(f"Composio list failed: {exc}") from exc
    if not accounts:
        return

    def _delete_all() -> None:
        sdk = _sdk()
        for acct in accounts:
            acct_id = getattr(acct, "id", None)
            if not acct_id:
                continue
            logger.info("Composio: deleting connected account %s", acct_id)
            try:
                sdk.connected_accounts.delete(acct_id)
            except Exception as exc:  # noqa: BLE001
                logger.warning("delete(%s) failed: %s", acct_id, exc)

    await asyncio.to_thread(_delete_all)


# ---------- internals -------------------------------------------------------

async def _list_active_connections(*, include_pending: bool = False) -> list[Any]:
    statuses = list(ACTIVE_STATUSES | (PENDING_STATUSES if include_pending else set()))

    def _list() -> list[Any]:
        sdk = _sdk()
        resp = sdk.connected_accounts.list(
            user_ids=[settings.composio_user_id],
            auth_config_ids=[settings.composio_googledocs_auth_config_id],
            statuses=statuses,
            limit=50,
        )
        return list(resp.items or [])

    return await asyncio.to_thread(_list)


# ---------- MCP client factory ----------------------------------------------

@asynccontextmanager
async def open_mcp_client() -> AsyncIterator[ComposioMCPClient]:
    """Open an authenticated Composio MCP session for Google Docs.

    Raises :class:`ComposioNotConnectedError` if Composio is unconfigured or
    the user has no ACTIVE Google connection yet.
    """
    _require_configured()
    accounts = await _list_active_connections()
    if not accounts:
        raise ComposioNotConnectedError(
            "Google Docs is not connected via Composio. Visit /oauth/google/login."
        )
    # Pick the first ACTIVE account id; we explicitly bind it to the session
    # below so the Tool Router doesn't have to guess.
    connected_account_id = getattr(accounts[0], "id", None)
    if not connected_account_id:
        raise ComposioAPIError("Active Google connection has no id field.")

    def _mint_session() -> tuple[str, dict[str, str]]:
        sdk = _sdk()
        # By default a Tool Router session only exposes Composio's meta-tools
        # (SEARCH_TOOLS, MULTI_EXECUTE_TOOL, etc.) and our agent never sees
        # the underlying GOOGLEDOCS_* slugs. `preload.tools` makes those slugs
        # appear directly in the MCP tool list so discovery finds them.
        #
        # `connected_accounts` explicitly binds the user's ACTIVE Google
        # connection to this session. Without it, the MCP responds with
        # "No active connection found for toolkit(s) 'googledocs'" even
        # though the connection exists on the Composio side.
        session = sdk.create(
            user_id=settings.composio_user_id,
            toolkits=[TOOLKIT_SLUG],
            preload={
                "tools": [
                    "GOOGLEDOCS_GET_DOCUMENT_PLAINTEXT",
                    "GOOGLEDOCS_GET_DOCUMENT_BY_ID",
                ]
            },
            connected_accounts={TOOLKIT_SLUG: connected_account_id},
        )
        url = session.mcp.url
        headers = dict(session.mcp.headers or {})
        if not url:
            raise ComposioAPIError("Composio tool router session missing mcp.url")
        return url, headers

    try:
        mcp_url, mcp_headers = await asyncio.to_thread(_mint_session)
    except ComposioAPIError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ComposioAPIError(f"Composio tool router session failed: {exc}") from exc

    async with ComposioMCPClient(mcp_url=mcp_url, headers=mcp_headers) as client:
        yield client
