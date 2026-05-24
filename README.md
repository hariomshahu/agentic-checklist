# Agentic Checklist Evaluator

An agentic AI app that evaluates whether a task brief is complete enough to start building. Paste a task description plus one or more document URLs — **Notion pages** and **Google Docs** are both supported — and the agent fetches each one through the right MCP server (Notion's hosted MCP for `notion.so`, **Composio's hosted MCP** for `docs.google.com`), then uses an OpenAI tool-calling agent to score the brief against a 7-point readiness checklist.

## What it checks

| # | Item              | What it means                                                                |
|---|-------------------|------------------------------------------------------------------------------|
| 1 | Task goal         | One-line statement of what the agent should accomplish.                      |
| 2 | Agent role        | Persona / scope the agent should adopt.                                      |
| 3 | Expected inputs   | What the user (or upstream system) provides.                                 |
| 4 | Expected outputs  | What the agent must return; format and consumers.                            |
| 5 | Tools required    | External APIs, MCP integrations, retrievers, function calls.                 |
| 6 | Guardrails        | Constraints, refusal rules, safety/PII handling.                             |
| 7 | Success criteria  | Measurable definition of done; evals or acceptance tests.                    |

For each item the agent returns `present`, an `evidence` quote (when present), or a one-sentence `note` describing what to add (when missing). It also returns a `completeness_score` (0-1), an `overall_summary`, and a `missing_summary`.

## Architecture

```mermaid
flowchart LR
    User[User Browser] -->|task + URLs| FE[React Frontend Vite]
    FE -->|POST /evaluate| API[FastAPI Backend]
    FE -.->|GET /oauth/notion/login| API
    FE -.->|GET /oauth/google/login| API
    API -->|OAuth + PKCE| NotionAuth[Notion OAuth Server]
    API -->|connect link| ComposioAPI[Composio REST API]
    User -.->|consent| NotionAuth
    User -.->|consent| ComposioAPI
    NotionAuth -->|code + state| API
    ComposioAPI -.->|active connection| API
    API --> Agent[OpenAI Tool-Calling Agent]
    Agent -->|fetch_notion_document| NotionMCP[MCP: mcp.notion.com\nBearer token]
    Agent -->|fetch_google_doc| ComposioMCP[MCP: Composio Tool Router\nx-api-key header]
    NotionMCP --> NotionAPIsvc[Notion API]
    ComposioMCP -->|Composio-managed OAuth| GoogleAPI[Google Docs API]
    Agent -->|structured output| API
    API -->|EvaluationResult JSON| FE
```

**Two-phase agent loop** inside `POST /evaluate`:

1. **Tool phase** — the agent exposes two tools, `fetch_notion_document(url)` and `fetch_google_doc(url)`, and picks one per URL based on the URL's hostname (`notion.so`/`notion.site` → Notion; `docs.google.com` → Google). Each call is dispatched to the corresponding MCP client (Notion over Streamable HTTP with the OAuth bearer token, with SSE as a fallback transport; Composio over Streamable HTTP with the `x-api-key` header). MCP sessions are opened lazily — only the providers actually referenced by the submitted URLs are connected. We loop until the model emits no more `tool_calls` (or hit a 6-iteration cap).
2. **Structured-output phase** — `chat.completions.parse` with `response_format=EvaluationResult` (Pydantic v2 model) so the JSON shape is guaranteed.

This keeps the "agentic" decision-making (which docs to fetch, when to stop) in the LLM, while the final JSON shape is a guaranteed Pydantic object the frontend can rely on.

## OAuth flows

### Notion (native, on our backend)

The backend implements the standards-based flow described in Notion's "Integrating your own MCP client" guide:

1. **Discovery** — `GET /.well-known/oauth-protected-resource` on the MCP URL (RFC 9470), then `GET /.well-known/oauth-authorization-server` on the returned issuer (RFC 8414).
2. **Dynamic client registration** — `POST /register` with our redirect URI (RFC 7591). Notion uses `token_endpoint_auth_method=none` (PKCE-protected public client; no `client_secret`).
3. **Authorization URL** — built with `code_challenge_method=S256` (RFC 7636); user is redirected to consent.
4. **Callback** — Notion redirects to `/oauth/notion/callback?code=...&state=...`. We validate `state`, exchange the code with the stored `code_verifier`, and persist the access + refresh tokens.
5. **Refresh** — `get_valid_access_token()` checks `expires_at` before each MCP call and refreshes via the refresh-token grant on demand. New `refresh_token`s are stored when returned (Notion rotates them).
6. **MCP transport** — `mcp.client.streamable_http.streamablehttp_client(url, headers={Authorization: "Bearer ..."})`, with `mcp.client.sse.sse_client` as fallback.

Discovery metadata and dynamic client credentials are cached in `backend/.notion_state.json` (gitignored). Tokens live in the same file. In-flight PKCE `code_verifier`s are kept in memory only with a 10-minute TTL.

### Google Docs (delegated to Composio)

Composio hosts the Google OAuth flow on its side, so our backend never sees Google credentials or tokens. We talk to Composio via the official Python SDK (`composio>=0.13`), wrapping the sync calls in `asyncio.to_thread` to keep FastAPI's event loop free.

1. **Connect link** — `composio.connected_accounts.link(user_id, auth_config_id, callback_url=...)` returns a one-time `redirect_url`.
2. **User consent** — `/oauth/google/login` 307s the browser to that `redirect_url`. The user grants Google access on a Composio-hosted consent page.
3. **Callback** — Composio handles Google's callback on its side, then redirects the user back to `frontend_google_return_url`. There is no backend callback endpoint on our side — Composio finalizes the connection internally.
4. **Status** — `/oauth/google/status` calls `composio.connected_accounts.list(user_ids=[...], auth_config_ids=[...], statuses=["ACTIVE"])` and reports `connected=true` when at least one account is returned.
5. **MCP** — the agent calls `composio.create(user_id=..., toolkits=["googledocs"], preload={"tools": ["GOOGLEDOCS_GET_DOCUMENT_PLAINTEXT", "GOOGLEDOCS_GET_DOCUMENT_BY_ID"]}, manage_connections=False, workbench={"enable": False})` to mint a Tool Router session that exposes exactly the two Google Docs fetch tools (and no meta-tools). It then opens an MCP Streamable HTTP connection to `session.mcp.url` with `session.mcp.headers` (which already contains `x-api-key`) and uses `GOOGLEDOCS_GET_DOCUMENT_PLAINTEXT` (falling back to `GOOGLEDOCS_GET_DOCUMENT_BY_ID`).
6. **Disconnect** — `composio.connected_accounts.delete(account_id)` per active account for this user/auth config.

No tokens are persisted on our side for Google. Composio rotates them transparently.

## Project layout

```text
agentic-checklist/
├── backend/
│   ├── app/
│   │   ├── main.py              # FastAPI app, OAuth endpoints, /evaluate
│   │   ├── agent.py             # OpenAI tool-calling loop (raw SDK variant)
│   │   ├── agent_langchain.py   # LangChain agent + dual-MCP routing (active)
│   │   ├── notion_session.py    # Wires Notion OAuth + token store + MCP client
│   │   ├── oauth.py             # Notion: discovery, PKCE, registration, refresh
│   │   ├── token_store.py       # Notion JSON persistence + in-memory PKCE state
│   │   ├── mcp_client.py        # Notion MCP: Streamable HTTP (SSE fallback)
│   │   ├── composio_session.py  # Composio REST: link/status/disconnect
│   │   ├── composio_client.py   # Composio MCP: x-api-key + Google Docs tool
│   │   ├── providers.py         # URL -> provider classification helper
│   │   ├── schemas.py           # Pydantic request/response models
│   │   ├── prompts.py           # System prompt + canonical checklist
│   │   └── config.py            # Settings (.env)
│   ├── requirements.txt
│   └── .env
├── frontend/
│   └── src/
│       ├── App.tsx
│       ├── api.ts
│       ├── types.ts
│       └── components/{TaskForm,ChecklistView,ProviderConnect}.tsx
└── README.md
```

## Setup

### Prerequisites

- Python 3.10+ (the `mcp` SDK requires 3.10 or newer)
- Node.js 18+
- An OpenAI API key
- A Notion account (no integration token needed — OAuth handles auth)
- *Optional, only for Google Docs:* a Composio account (free tier works) and a Google account

### 1. Backend

```bash
cd backend
python3.10 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # then fill OPENAI_API_KEY
uvicorn app.main:app --reload --port 8000
```

`/healthz` shows config + connection state:

```bash
curl http://localhost:8000/healthz
# { "ok": true, "model": "gpt-4o-mini", "openai_configured": true,
#   "notion_mcp_url": "https://mcp.notion.com/mcp",
#   "notion": { "connected": false, ... } }
```

### 2. Frontend

```bash
cd frontend
npm install
npm run dev   # http://localhost:5173
```

### 3. Connect Notion

In the running web app, click **Connect Notion**. The browser is redirected to Notion's OAuth consent page; after you approve, Notion redirects back to `http://localhost:8000/oauth/notion/callback`, the backend exchanges the code for tokens, and you're sent back to the app. The status pill turns green.

You can now paste any Notion URL the connected account can read.

### 4. Connect Google Docs (optional)

Skip this if you only want to evaluate Notion docs. Otherwise:

1. Sign up at [composio.dev](https://composio.dev) and copy your API key from **Settings → API Keys**.
2. In the dashboard, **Toolkits → Google Docs → Set up auth**. Pick **Composio-managed OAuth** for the quickest start (no Google Cloud Console work needed); you can swap to your own Google OAuth client later without code changes. Save the auth config and copy its id.
3. Add these to `backend/.env`:

   ```bash
   COMPOSIO_API_KEY=ak_...
   COMPOSIO_GOOGLEDOCS_AUTH_CONFIG_ID=ac_...
   COMPOSIO_USER_ID=default
   ```

   No pre-created MCP server is required — the backend uses the Composio Python SDK's Tool Router (`composio.create(user_id=..., toolkits=["googledocs"])`) to mint a single-purpose MCP URL on demand.

4. Restart `uvicorn`. The "Google Docs" pill in the web app changes from "not configured" to "not connected". Click **Connect Google Docs** to open the Composio-hosted Google consent page; after you approve, you're sent back to the app and the pill turns green.

You can now paste any Google Docs URL the connected Google account can read, alongside (or instead of) Notion URLs.

## API

| Method | Path                          | Purpose                                  |
|--------|-------------------------------|------------------------------------------|
| GET    | `/healthz`                    | Liveness + config snapshot               |
| POST   | `/evaluate`                   | Run the agent (returns `EvaluateResponse`) |
| GET    | `/oauth/notion/status`        | `{ connected, expires_at, has_refresh_token }` |
| GET    | `/oauth/notion/login`         | 307 redirect to Notion's consent page    |
| GET    | `/oauth/notion/callback`      | OAuth callback (Notion calls this)       |
| POST   | `/oauth/notion/disconnect`    | Clear stored tokens                      |
| GET    | `/oauth/google/status`        | `{ connected, configured, ... }` (Composio) |
| GET    | `/oauth/google/login`         | 307 redirect to Composio's hosted Google consent page |
| POST   | `/oauth/google/disconnect`    | Delete the Composio-managed connected account |

### Example: `curl` against the API

```bash
curl -X POST http://localhost:8000/evaluate \
  -H 'Content-Type: application/json' \
  -d '{
    "task_description": "Build an agent that triages incoming customer support tickets and drafts a first response.",
    "document_urls": [
      "https://www.notion.so/yourworkspace/Ticket-Triage-Brief-abcdef0123456789abcdef0123456789"
    ]
  }'
```

If you have not yet connected Notion, `/evaluate` returns:

```json
{ "detail": "Notion is not connected. Connect via /oauth/notion/login first." }
```

with HTTP 401.

## Limitations / future work

- Single-user: only one Notion account can be connected at a time. Multi-user would need session cookies + a per-user token table.
- No mid-session token refresh during a long-running MCP session — we refresh proactively *before* opening the connection. With Notion's 1-hour access tokens and per-`/evaluate` sessions of seconds, this is fine.
- No streaming progress events. SSE from `/evaluate` ("fetching 1/2…", "evaluating…") would be a nice add.
- Adding more providers means dropping a sibling MCP client into `app/` and a new tool into the agent — the URL hostname router in `app/providers.py` already encodes the pattern.

## Tech

- **Backend:** Python 3.10+, FastAPI, Uvicorn, `openai` (>=1.40), `mcp` Python SDK (Streamable HTTP + SSE clients), `httpx`, Pydantic v2.
- **MCP servers:**
  - Notion: `https://mcp.notion.com/mcp` (Streamable HTTP), `https://mcp.notion.com/sse` fallback, OAuth 2.0 + PKCE.
  - Google Docs (via Composio): on-demand Tool Router session via the `composio` Python SDK (`composio>=0.13`). Composio manages Google OAuth on its side; MCP URL + headers are minted from `composio.create(user_id=..., toolkits=["googledocs"])`.
- **Frontend:** Vite + React + TypeScript, plain CSS.
- **LLM:** OpenAI `gpt-4o-mini` (configurable via `.env`).
