import { useCallback, useEffect, useState } from "react";
import { api, request } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";
import "./proof.css";

const BASE = "/admin/proof";
const time = (at) => new Date(at).toLocaleString();

// What was blocked, what was allowed out, and a self-test. Owner only. Every word comes from the server.
export default function ProofPage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [testing, setTesting] = useState(false);

  const load = useCallback(() => request(BASE).then(setData).catch((e) => setError(e.message)), []);
  useEffect(() => {
    load();
  }, [load]);

  async function test() {
    setError("");
    setTesting(true);
    try {
      await request(`${BASE}/self-test`, { method: "POST" });
      await load();
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setTesting(false);
    }
  }

  const tested = data?.self_test;
  return (
    <main className="page panel proof">
      <header className="page-header">
        <div>
          <p className="eyebrow">PRIVACY PROOF</p>
          <h1>See what tried to leave.</h1>
          <p className="muted">
            Read from this server&apos;s own audit log. It is evidence, not a guarantee: the report also lists the
            known gaps.
          </p>
        </div>
      </header>
      <ErrorNotice error={error} />
      {!data && !error && <p role="status" className="muted">Checking…</p>}
      {data && (
        <>
          <p className="muted">Version {data.version}. {data.computer}. Checked {time(data.at)}.</p>
          <Table title="Now" headings={["Part", "State", "Details"]} rows={data.state.map((row) => [
            row.name, <Mark key="mark" good={row.good}>{row.value}</Mark>, row.detail])} />

          <section className="hub-section">
            <h2>Self-test</h2>
            <p className="muted">
              Really tries to get out of the server and of an isolated program, to read another user&apos;s documents and to
              use a tool without permission. It can take a minute.
            </p>
            <div className="proof-actions">
              <button className="primary" type="button" onClick={test} disabled={testing}>
                {testing ? "Testing…" : "Run the self-test"}
              </button>
              <a className="secondary" href={`${api.baseUrl}${BASE}/report`} download>Download the report</a>
            </div>
            <div role="status">
              {testing ? "The self-test is running." : tested ? `Last run ${time(tested.at)} by ${tested.by}.` : "No finished self-test in the audit log."}
            </div>
            {tested && !testing && (
              <Table headings={["Attempt", "Result", "Why"]} rows={tested.results.map((row) => [row.name,
                <Mark key="mark" good={{ passed: true, FAILED: false }[row.result]}>{row.result}</Mark>, row.reason])} />
            )}
          </section>

          <Table title="Blocked attempts" headings={["Time", "Kind", "Destination"]}
            note={`${data.counts.blocked} in the log, ${data.counts.self_test} of them made by the self-test.`}
            rows={data.blocked.map((row) => [time(row.at), row.kind, row.target + (row.self_test ? " (self-test)" : "")])} />
          <Table title="Exceptions that were opened" headings={["Time", "What", "By"]}
            note={`${data.counts.exceptions} in the log.`}
            rows={data.exceptions.map((row) => [time(row.at), row.what, row.by])} />
          <Table title="Outside programs" headings={["Time", "Program", "What the isolation probe said"]}
            note={`${data.counts.children} starts in the log. Ollama and Docker are started in another way and are not listed.`}
            rows={data.children.map((row) => [time(row.at), row.name, row.probe])} />
        </>
      )}
    </main>
  );
}

// The word itself carries the meaning; the colour only repeats it.
function Mark({ good, children }) {
  return <strong className={good === true ? "proof-good" : good === false ? "proof-bad" : ""}>{children}</strong>;
}

function Table({ title, note, headings, rows }) {
  return (
    <section className="hub-section">
      {title && <h2>{title}</h2>}
      {note && <p className="muted">{note}{rows.length > 0 && ` Newest first, ${rows.length} shown.`}</p>}
      {rows.length > 0 && (
        <div className="proof-scroll">
          <table>
            <thead><tr>{headings.map((heading) => <th scope="col" key={heading}>{heading}</th>)}</tr></thead>
            <tbody>
              {rows.map((cells, row) => <tr key={row}>{cells.map((cell, column) => <td key={column}>{cell}</td>)}</tr>)}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
