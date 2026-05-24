import { useCallback, useEffect, useState } from "react";
import { TaskForm } from "./components/TaskForm";
import { ChecklistView } from "./components/ChecklistView";
import { ProviderConnect } from "./components/ProviderConnect";
import {
  disconnectGoogle,
  disconnectNotion,
  evaluateBrief,
  getGoogleStatus,
  getNotionStatus,
  googleLoginUrl,
  notionLoginUrl,
} from "./api";
import type { EvaluateResponse, GoogleStatus, NotionStatus } from "./types";

export default function App() {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<EvaluateResponse | null>(null);

  const [notion, setNotion] = useState<NotionStatus | null>(null);
  const [google, setGoogle] = useState<GoogleStatus | null>(null);
  const [statusLoading, setStatusLoading] = useState(true);

  const refreshStatus = useCallback(async () => {
    setStatusLoading(true);
    try {
      const [n, g] = await Promise.all([
        getNotionStatus().catch(() => ({
          connected: false,
          expires_at: null,
          has_refresh_token: false,
        })),
        getGoogleStatus().catch(() => ({
          connected: false,
          expires_at: null,
          has_refresh_token: false,
          configured: false,
        })),
      ]);
      setNotion(n);
      setGoogle(g);
    } finally {
      setStatusLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshStatus();
    const params = new URLSearchParams(window.location.search);
    if (params.has("notion") || params.has("google")) {
      const url = new URL(window.location.href);
      url.searchParams.delete("notion");
      url.searchParams.delete("google");
      window.history.replaceState({}, "", url.toString());
    }
  }, [refreshStatus]);

  const handleSubmit = async (taskDescription: string, urls: string[]) => {
    setLoading(true);
    setError(null);
    setData(null);
    try {
      const res = await evaluateBrief({
        task_description: taskDescription,
        document_urls: urls,
      });
      setData(res);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="container">
      <header className="page-header">
        <h1>Agentic Checklist Evaluator</h1>
        <p className="tagline">
          Paste a task description and any Notion or Google Docs URLs. The
          agent fetches them via their respective MCP servers (Notion-hosted
          for Notion, Composio-hosted for Google Docs) and checks whether your
          brief is ready to build.
        </p>
      </header>

      <div className="provider-stack">
        <ProviderConnect
          providerLabel="Notion"
          connected={notion?.connected ?? false}
          loading={statusLoading}
          loginUrl={notionLoginUrl()}
          onDisconnect={async () => {
            try {
              await disconnectNotion();
            } finally {
              void refreshStatus();
            }
          }}
          hint={
            "Required only if you want to attach Notion document URLs. " +
            "Opens Notion's OAuth consent page."
          }
        />
        <ProviderConnect
          providerLabel="Google Docs"
          connected={google?.connected ?? false}
          loading={statusLoading}
          loginUrl={googleLoginUrl()}
          disabled={!!google && !google.configured}
          disabledMessage={
            "Composio is not configured on the backend. Set " +
            "COMPOSIO_API_KEY, COMPOSIO_MCP_SERVER_ID, and " +
            "COMPOSIO_GOOGLEDOCS_AUTH_CONFIG_ID in backend/.env."
          }
          onDisconnect={async () => {
            try {
              await disconnectGoogle();
            } finally {
              void refreshStatus();
            }
          }}
          hint={
            "Required only if you want to attach Google Docs URLs. " +
            "Opens a Composio-hosted Google consent page."
          }
        />
      </div>

      <TaskForm loading={loading} onSubmit={handleSubmit} />

      {error && (
        <div className="error" role="alert">
          <strong>Error:</strong> {error}
        </div>
      )}

      {data && <ChecklistView data={data} />}

      {loading && (
        <p className="loading-hint">
          Fetching documents and evaluating... this can take 10-30 seconds.
        </p>
      )}
    </main>
  );
}
