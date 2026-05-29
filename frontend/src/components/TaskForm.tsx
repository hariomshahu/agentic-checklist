import { useState } from "react";

interface Props {
  loading: boolean;
  onSubmit: (taskDescription: string, urls: string[]) => void;
}

export function TaskForm({ loading, onSubmit }: Props) {
  const [taskDescription, setTaskDescription] = useState("");
  const [urls, setUrls] = useState<string[]>([""]);

  const updateUrl = (idx: number, value: string) => {
    setUrls((prev) => prev.map((u, i) => (i === idx ? value : u)));
  };

  const addUrl = () => setUrls((prev) => [...prev, ""]);
  const removeUrl = (idx: number) =>
    setUrls((prev) => (prev.length === 1 ? prev : prev.filter((_, i) => i !== idx)));

  const handleSubmit = (e: React.FormEvent) => {
    e.preventDefault();
    const cleanUrls = urls.map((u) => u.trim()).filter(Boolean);
    onSubmit(taskDescription.trim(), cleanUrls);
  };

  const canSubmit = taskDescription.trim().length > 0 && !loading;

  return (
    <form onSubmit={handleSubmit} className="task-form">
      <label className="field">
        <span className="field-label">Task description</span>
        <textarea
          value={taskDescription}
          onChange={(e) => setTaskDescription(e.target.value)}
          placeholder="Describe the agent task you want to build..."
          rows={5}
          disabled={loading}
        />
      </label>

      <div className="field">
        <span className="field-label">Document URLs (optional)</span>
        <p className="hint">
          Paste one or more Notion or Google Docs URLs the connected accounts
          can read. The agent picks the right fetch tool per URL. Leave blank
          to evaluate the description on its own.
        </p>
        {urls.map((url, idx) => (
          <div className="url-row" key={idx}>
            <input
              type="url"
              value={url}
              onChange={(e) => updateUrl(idx, e.target.value)}
              placeholder="https://www.notion.so/... | https://app.notion.com/p/... | https://docs.google.com/document/..."
              disabled={loading}
            />
            <button
              type="button"
              className="btn-secondary"
              onClick={() => removeUrl(idx)}
              disabled={loading || urls.length === 1}
              aria-label="Remove URL"
            >
              -
            </button>
          </div>
        ))}
        <button
          type="button"
          className="btn-secondary add-url"
          onClick={addUrl}
          disabled={loading}
        >
          + Add another URL
        </button>
      </div>

      <button type="submit" className="btn-primary" disabled={!canSubmit}>
        {loading ? "Evaluating..." : "Evaluate brief"}
      </button>
    </form>
  );
}
