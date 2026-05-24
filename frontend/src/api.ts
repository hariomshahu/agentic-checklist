import type {
  EvaluateRequest,
  EvaluateResponse,
  GoogleStatus,
  NotionStatus,
} from "./types";

export const API_BASE =
  import.meta.env.VITE_API_BASE ?? "http://localhost:8000";

async function asJson<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) detail = body.detail;
    } catch {
      // ignore parse errors
    }
    const err = new Error(detail) as Error & { status?: number };
    err.status = res.status;
    throw err;
  }
  return res.json() as Promise<T>;
}

export async function evaluateBrief(
  payload: EvaluateRequest,
): Promise<EvaluateResponse> {
  const res = await fetch(`${API_BASE}/evaluate`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return asJson<EvaluateResponse>(res);
}

export async function getNotionStatus(): Promise<NotionStatus> {
  const res = await fetch(`${API_BASE}/oauth/notion/status`);
  return asJson<NotionStatus>(res);
}

export async function disconnectNotion(): Promise<void> {
  const res = await fetch(`${API_BASE}/oauth/notion/disconnect`, {
    method: "POST",
  });
  await asJson<{ ok: boolean }>(res);
}

export function notionLoginUrl(): string {
  return `${API_BASE}/oauth/notion/login`;
}

export async function getGoogleStatus(): Promise<GoogleStatus> {
  const res = await fetch(`${API_BASE}/oauth/google/status`);
  return asJson<GoogleStatus>(res);
}

export async function disconnectGoogle(): Promise<void> {
  const res = await fetch(`${API_BASE}/oauth/google/disconnect`, {
    method: "POST",
  });
  await asJson<{ ok: boolean }>(res);
}

export function googleLoginUrl(): string {
  return `${API_BASE}/oauth/google/login`;
}
