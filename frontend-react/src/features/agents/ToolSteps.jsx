import { useState } from "react";
import { api } from "../../api";

// The query behind a table answer. Only a click makes it an example for later questions.
function Query({ sql, sessionId }) {
  const [note, setNote] = useState("");
  const remember = () => api.rememberQuery(sessionId, sql)
    .then(() => setNote("Remembered. You can delete it in Settings."))
    .catch((error) => setNote(error.message));
  return (
    <>
      <pre>{sql}</pre>
      <button className="secondary" type="button" onClick={remember}>Remember this query</button> <span role="status">{note}</span>
    </>
  );
}

// What an agent did, under its answer. Plain text: a reason can repeat words of a tool that others wrote.
export default function ToolSteps({ steps, sessionId }) {
  if (!steps?.length) return null;
  return (
    <details className="tool-steps" open>
      <summary>Tool steps ({steps.length})</summary>
      <ol>
        {steps.map((step, index) => (
          <li key={index}>
            {step.tool}: {step.allowed ? "allowed" : "refused"}. {step.why}
            {step.sql && <Query sql={step.sql} sessionId={sessionId} />}
          </li>
        ))}
      </ol>
    </details>
  );
}
