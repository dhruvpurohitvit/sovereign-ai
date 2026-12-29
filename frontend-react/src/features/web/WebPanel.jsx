import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import ApprovalDialog from "./ApprovalDialog";
import { announceChange, useWebStatus, web } from "./useWeb";

const durations = [[15, "15 minutes"], [60, "1 hour"], [240, "4 hours"]];
const nothing = { restricted: "", waiting: [], entries: [] };

function Results({ entries, canAsk, onOpen }) {
  if (!entries.length) return null;
  return (
    <details className="web-results" open>
      <summary>From the web ({entries.length})</summary>
      {entries.map((entry, index) => (
        <section key={index}>
          <h3>{entry.kind === "search" ? `Search: ${entry.text}` : "Page"}</h3>
          {!entry.results.length && <p className="muted">Nothing was found.</p>}
          {entry.results.map((result, place) => (
            <article key={place}>
              {/* Not a link: a click would send the request from the browser, past the approval. */}
              <code>{result.url}</code>
              <p>{result.text.length > 600 ? `${result.text.slice(0, 600)}…` : result.text}</p>
              {entry.kind === "search" && canAsk && (
                <button type="button" className="text-button" onClick={() => onOpen(result.url)}>
                  Read this page…
                </button>
              )}
            </article>
          ))}
        </section>
      ))}
    </details>
  );
}

// Web search inside a chat. Shows nothing at all when the server says that it does not exist.
export default function WebPanel({ sessionId, onSession, refresh }) {
  const status = useWebStatus();
  const [query, setQuery] = useState("");
  const [minutes, setMinutes] = useState(15);
  const [proposal, setProposal] = useState(null);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState("");
  const [held, setHeld] = useState({ sessionId: "", ...nothing });
  const exists = !!status;

  const load = useCallback(async (id) => {
    if (!id) return;
    try {
      setHeld({ sessionId: id, ...(await web.chat(id)) });
    } catch {
      setHeld({ sessionId: id, ...nothing });
    }
  }, []);

  useEffect(() => {
    // The server holds what belongs to the chat; an answer that just finished may have asked for a search.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (exists) load(sessionId);
  }, [exists, sessionId, refresh, load]);

  if (!exists) return null;
  const chat = held.sessionId === sessionId ? held : nothing;

  async function attempt(action) {
    setError("");
    try {
      await action();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  const propose = (kind, text) => attempt(async () => {
    let id = sessionId;
    if (!id) {
      id = (await api.newSession()).session_id;
      onSession(id);
    }
    setProposal(await web.propose(id, kind, text));
  });

  const turnOn = () => attempt(async () => {
    await web.turnOn(minutes);
    announceChange();
  });

  async function send() {
    setSending(true);
    await attempt(async () => {
      await web.approve(proposal.id);
      setQuery("");
    });
    setSending(false);
    setProposal(null);
    load(sessionId);
  }

  async function reject() {
    const { id } = proposal;
    setProposal(null);
    await attempt(() => web.reject(id));
    load(sessionId);
  }

  return (
    <section className="web-panel" aria-label="Web search">
      {chat.restricted && <p className="notice">{chat.restricted}</p>}
      {/* An "agent" entry only marks the chat; it holds no text. */}
      <Results entries={chat.entries.filter((entry) => entry.kind !== "agent")} canAsk={status.on} onOpen={(url) => propose("fetch", url)} />
      {error && <p className="notice error" role="alert">{error}</p>}
      {status.on && chat.waiting.map((waiting) => waiting.id !== proposal?.id && (
        <p key={waiting.id} className="row-actions">
          <span>Waiting for your decision: “{waiting.text}”</span>
          <button type="button" className="secondary" onClick={() => setProposal(waiting)}>Look at it</button>
        </p>
      ))}
      {!status.set_up && <p className="muted">Web search: {status.message}</p>}
      {status.set_up && !status.on && status.can_switch && (
        <p className="row-actions">
          <label>
            Web search is off. Turn it on for{" "}
            <select value={minutes} onChange={(e) => setMinutes(Number(e.target.value))}>
              {durations.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <button type="button" className="secondary" onClick={turnOn}>Turn on</button>
        </p>
      )}
      {status.on && (
        <form className="search-line" onSubmit={(e) => { e.preventDefault(); propose("search", query.trim()); }}>
          <input value={query} onChange={(e) => setQuery(e.target.value)} maxLength={200} aria-label="Search the web"
            placeholder="Search the web (you see the exact text before it is sent)" />
          <button className="secondary" disabled={!query.trim()}>Check…</button>
        </form>
      )}
      {proposal && <ApprovalDialog proposal={proposal} sending={sending} onSend={send} onReject={reject} />}
    </section>
  );
}
