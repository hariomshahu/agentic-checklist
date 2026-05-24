export type ChecklistKey =
  | "task_goal"
  | "agent_role"
  | "expected_inputs"
  | "expected_outputs"
  | "tools_required"
  | "guardrails"
  | "success_criteria";

export interface ChecklistItem {
  key: ChecklistKey;
  label: string;
  present: boolean;
  evidence: string;
  note: string;
}

export interface EvaluationResult {
  items: ChecklistItem[];
  completeness_score: number;
  missing_summary: string;
  overall_summary: string;
}

export interface EvaluateResponse {
  result: EvaluationResult;
  fetched_documents: string[];
}

export interface EvaluateRequest {
  task_description: string;
  document_urls: string[];
}

export interface NotionStatus {
  connected: boolean;
  expires_at: number | null;
  has_refresh_token: boolean;
}

export interface GoogleStatus {
  connected: boolean;
  expires_at: number | null;
  has_refresh_token: boolean;
  configured: boolean;
}
