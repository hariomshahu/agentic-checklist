import type { EvaluateResponse } from "../types";

interface Props {
  data: EvaluateResponse;
}

export function ChecklistView({ data }: Props) {
  const { result, fetched_documents } = data;
  const score = Math.round(result.completeness_score * 100);
  const presentCount = result.items.filter((i) => i.present).length;

  return (
    <section className="checklist">
      <header className="checklist-header">
        <h2>Evaluation</h2>
        <div className="score-row">
          <div className="score-bar" aria-label={`${score}% complete`}>
            <div className="score-fill" style={{ width: `${score}%` }} />
          </div>
          <span className="score-text">
            {presentCount} / {result.items.length} present ({score}%)
          </span>
        </div>
        <p className="summary">{result.overall_summary}</p>
      </header>

      <ul className="items">
        {result.items.map((item) => (
          <li
            key={item.key}
            className={`item ${item.present ? "item-present" : "item-missing"}`}
          >
            <div className="item-row">
              <span className="status" aria-hidden>
                {item.present ? "✓" : "✗"}
              </span>
              <span className="label">{item.label}</span>
            </div>
            {item.present && item.evidence && (
              <blockquote className="evidence">{item.evidence}</blockquote>
            )}
            {!item.present && item.note && <p className="note">{item.note}</p>}
          </li>
        ))}
      </ul>

      {result.missing_summary && (
        <div className="missing-summary">
          <h3>What's missing</h3>
          <p>{result.missing_summary}</p>
        </div>
      )}

      {fetched_documents.length > 0 && (
        <div className="fetched">
          <h3>Documents fetched</h3>
          <ul>
            {fetched_documents.map((url) => (
              <li key={url}>
                <a href={url} target="_blank" rel="noreferrer">
                  {url}
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}
    </section>
  );
}
