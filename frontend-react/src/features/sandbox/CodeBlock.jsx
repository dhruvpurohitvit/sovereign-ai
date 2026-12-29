import { useState } from "react";
import ErrorNotice from "../../components/ErrorNotice";
import { allowAgain, runGuarded } from "./guardedRun";

const STOPPED = {
  timeout: "it ran too long",
  memory: "it used too much memory",
  output: "it printed too much",
  violation: "it tried to reach something outside the sandbox",
  malformed: "it sent an unexpected message",
  blocked: "of an earlier problem",
};

// Output can arrive in thousands of small pieces; draw it at most ten times a second.
function collector(show) {
  let text = "";
  let timer = null;
  return ({ text: piece }) => {
    text += piece;
    timer ??= window.setTimeout(() => { timer = null; show(text); }, 100);
  };
}

/** One finished code block. Python gets a button; only a click on it runs the code. */
export default function CodeBlock({ code, python, sessionId }) {
  const [running, setRunning] = useState(false);
  const [output, setOutput] = useState(null); // null until the first run
  const [stopped, setStopped] = useState(""); // the reason, while Python is blocked
  const [error, setError] = useState("");

  async function run() {
    setRunning(true);
    setError("");
    setOutput("");
    let live = true;
    const result = await runGuarded(code, collector((text) => live && setOutput(text)), sessionId);
    live = false;
    setOutput([result.stdout, result.stderr].filter(Boolean).join("\n"));
    setStopped(result.blocked ? result.reason : "");
    setRunning(false);
  }

  async function allow() {
    try {
      await allowAgain();
      setStopped("");
      setError("");
    } catch (requestError) {
      setError(`Python stays blocked: ${requestError.message}`);
    }
  }

  return (
    <div className="code-block">
      <pre>{code}</pre>
      {python && (
        <>
          <div className="row-actions">
            <button type="button" className="secondary" onClick={run} disabled={running || Boolean(stopped)}>
              {running ? "Running…" : stopped ? `Stopped: ${STOPPED[stopped]}` : "Run in the browser"}
            </button>
            {stopped && <button type="button" className="text-button" onClick={allow}>Allow again</button>}
            <small className="muted">
              Runs on this device without network access. It has numpy and pandas, but no other packages and no input().
              It can open copies of this chat's files by name; changes to them are not kept.
            </small>
          </div>
          <ErrorNotice error={error} />
          {output !== null && (
            <pre className="code-output" aria-live="polite" aria-label="Output">
              {output || (running ? "Starting Python…" : stopped ? "" : "(no output)")}
            </pre>
          )}
        </>
      )}
    </div>
  );
}
