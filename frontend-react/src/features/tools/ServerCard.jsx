import { useState } from "react";
import { toolsApi } from "./toolsApi";

function Review({ review, onApprove, onClose }) {
  const { server } = review;
  const facts = [
    ["Command", [server.program, ...server.args]],
    ["May read", server.readable],
    ["May change", server.writable],
  ];
  return (
    <div className="tool-review">
      <h3>Check this before it may run</h3>
      {facts.map(([label, items]) => (
        <div key={label}>
          <small>{label}</small>{" "}
          {items.length ? items.map((item, index) => <code key={index}>{item}</code>) : <span>nothing</span>}
        </div>
      ))}
      <div>
        <small>If any of these files changes later, the server is blocked until you approve it again</small>
        {Object.entries(review.files).map(([path, hash]) => (
          <code key={path} title={hash}>{path} · {hash.slice(0, 12)}…</code>
        ))}
      </div>
      {review.warnings.map((warning) => <p className="notice error" key={warning}>{warning}</p>)}
      <p className="muted">
        Not checked: modules it loads from other folders. It never gets a network connection.
      </p>
      <button className="primary" onClick={() => onApprove(review.seen)}>Approve this program</button>{" "}
      <button className="secondary" onClick={onClose}>Close</button>
    </div>
  );
}

// `run` calls the action, shows its error and reloads the page's data. It returns the answer, or null.
export default function ServerCard({ server, run, busy }) {
  const [review, setReview] = useState(null);

  async function approve(seen) {
    if (await run(() => toolsApi.approveServer(server.name, seen))) setReview(null);
  }

  return (
    <div className="tool-card">
      <div className="tool-head">
        <strong>{server.name}</strong>
        <small>{server.running ? "running" : server.approved ? "approved, not running" : "off"}</small>
        <small>{server.local_only ? "local only" : "results count as web content"}</small>
      </div>
      {server.reason && <p className="muted">{server.reason}</p>}
      <div className="tool-actions">
        <button className="secondary" disabled={busy}
          onClick={async () => setReview(await run(() => toolsApi.reviewServer(server.name)))}>
          Review program
        </button>
        {server.approved && (
          <>
            <button className="secondary" disabled={busy} onClick={() => run(() => toolsApi.inspectServer(server.name))}>
              Start and list its tools
            </button>
            <button className="secondary" disabled={busy} onClick={() => run(() => toolsApi.revokeServer(server.name))}>
              Take approval back
            </button>
          </>
        )}
        <button className="text-button" disabled={busy}
          onClick={() => window.confirm(`Remove ${server.name}, its approvals and its grants?`)
            && run(() => toolsApi.removeServer(server.name))}>
          Remove
        </button>
      </div>
      {review && <Review review={review} onApprove={approve} onClose={() => setReview(null)} />}
    </div>
  );
}
