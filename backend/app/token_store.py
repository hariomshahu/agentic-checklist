from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import settings

PKCE_TTL_SECONDS = 600  # 10 minutes


# ---------- on-disk store -----------------------------------------------------

_lock = threading.RLock()


def _read_state() -> dict[str, Any]:
    path = settings.state_file
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _write_state(state: dict[str, Any]) -> None:
    path = settings.state_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2, sort_keys=True), encoding="utf-8")


def get_metadata() -> dict[str, Any] | None:
    with _lock:
        return _read_state().get("metadata")


def save_metadata(metadata: dict[str, Any]) -> None:
    with _lock:
        state = _read_state()
        state["metadata"] = metadata
        _write_state(state)


def get_client_credentials() -> dict[str, Any] | None:
    with _lock:
        return _read_state().get("client_credentials")


def save_client_credentials(credentials: dict[str, Any]) -> None:
    with _lock:
        state = _read_state()
        state["client_credentials"] = credentials
        _write_state(state)


@dataclass
class StoredTokens:
    access_token: str
    refresh_token: str | None
    expires_at: float | None
    token_type: str = "Bearer"
    scope: str | None = None

    @property
    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return time.time() >= (self.expires_at - 30)  # 30s safety margin

    def to_dict(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "token_type": self.token_type,
            "scope": self.scope,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "StoredTokens":
        return cls(
            access_token=data["access_token"],
            refresh_token=data.get("refresh_token"),
            expires_at=data.get("expires_at"),
            token_type=data.get("token_type") or "Bearer",
            scope=data.get("scope"),
        )


def load_tokens() -> StoredTokens | None:
    with _lock:
        raw = _read_state().get("tokens")
        if not raw:
            return None
        try:
            return StoredTokens.from_dict(raw)
        except (KeyError, TypeError):
            return None


def save_tokens(tokens: StoredTokens) -> None:
    with _lock:
        state = _read_state()
        state["tokens"] = tokens.to_dict()
        _write_state(state)


def clear_tokens() -> None:
    with _lock:
        state = _read_state()
        state.pop("tokens", None)
        _write_state(state)


# ---------- in-memory PKCE flow store -----------------------------------------

@dataclass
class PendingFlow:
    code_verifier: str
    redirect_uri: str
    created_at: float = field(default_factory=time.time)


_pending_flows: dict[str, PendingFlow] = {}
_flow_lock = threading.Lock()


def _gc_expired(now: float) -> None:
    expired = [s for s, f in _pending_flows.items() if now - f.created_at > PKCE_TTL_SECONDS]
    for s in expired:
        _pending_flows.pop(s, None)


def remember_flow(state: str, code_verifier: str, redirect_uri: str) -> None:
    with _flow_lock:
        _gc_expired(time.time())
        _pending_flows[state] = PendingFlow(code_verifier=code_verifier, redirect_uri=redirect_uri)


def take_flow(state: str) -> PendingFlow | None:
    with _flow_lock:
        _gc_expired(time.time())
        return _pending_flows.pop(state, None)
