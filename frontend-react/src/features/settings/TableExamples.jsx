import { useEffect, useState } from "react";
import { api } from "../../api";

// The questions about tables that this person chose to have remembered.
export default function TableExamples({ submitting }) {
  const [examples, setExamples] = useState([]);
  const load = () => api.tableExamples().then((answer) => setExamples(answer.examples));
  useEffect(() => { submitting(load); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const forget = (id) => submitting(async () => {
    await api.forgetQuery(id);
    await load();
    return "The question was deleted.";
  });

  return (
    <section className="tool-steps">
      <h2>Remembered table questions</h2>
      <p>Only you have these. The Data agent gets the closest ones as examples for a new question.</p>
      {!examples.length && <p>None yet. Use "Remember this query" under an answer about a table.</p>}
      <ul>
        {examples.map(({ id, question, sql }) => (
          <li key={id}>
            {question}
            <pre>{sql}</pre>
            <button className="secondary" type="button" onClick={() => forget(id)} aria-label={`Delete: ${question}`}>Delete</button>
          </li>
        ))}
      </ul>
    </section>
  );
}
