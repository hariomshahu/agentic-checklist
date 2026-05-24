"""Settings loaded from environment / .env."""
from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # ---- Notion (native MCP, full OAuth on our side) -----------------------
    notion_mcp_url: str = "https://mcp.notion.com/mcp"
    oauth_redirect_uri: str = "http://localhost:8000/oauth/notion/callback"
    frontend_return_url: str = "http://localhost:5173/?notion=connected"
    frontend_origin: str = "http://localhost:5173"

    notion_state_path: str = ".notion_state.json"

    # ---- Composio (hosted MCP for Google Docs, via Tool Router) ------------
    # Generated in the Composio dashboard:
    #   1. Settings -> API Keys                                -> COMPOSIO_API_KEY
    #   2. Toolkits -> Google Docs -> Set up auth              -> COMPOSIO_GOOGLEDOCS_AUTH_CONFIG_ID
    # No pre-created MCP server is required - we mint a Tool Router session
    # on demand via `composio.create(user_id=..., toolkits=["googledocs"])`.
    composio_api_key: str = ""
    composio_googledocs_auth_config_id: str = ""
    # Stable per-install user id (this app is single-user / local).
    composio_user_id: str = "default"

    # Where Composio sends the user back to after the Google consent screen.
    frontend_google_return_url: str = "http://localhost:5173/?google=connected"

    @property
    def state_file(self) -> Path:
        path = Path(self.notion_state_path)
        if not path.is_absolute():
            path = Path(__file__).resolve().parent.parent / path
        return path

    @property
    def composio_configured(self) -> bool:
        return bool(
            self.composio_api_key
            and self.composio_googledocs_auth_config_id
        )


settings = Settings()
