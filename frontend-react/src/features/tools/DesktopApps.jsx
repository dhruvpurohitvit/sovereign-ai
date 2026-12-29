import { useCallback, useEffect, useState } from "react";
import ErrorNotice from "../../components/ErrorNotice";
import { toolsApi } from "./toolsApi";

// Which programs on this computer an agent may read and, with a click for each action, operate.
export default function DesktopApps() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const load = useCallback(() => toolsApi.desktop().then(setData).catch((e) => setError(e.message)), []);
  useEffect(() => {
    load();
  }, [load]);

  async function change(action, program) {
    setError("");
    await action(program).catch((e) => setError(e.message));
    await load();
  }

  if (!data) return <ErrorNotice error={error} />;
  const others = data.open.filter(({ program }) => !data.allowed.includes(program));
  return (
    <section className="hub-section">
      <h2>Apps on this computer</h2>
      <ErrorNotice error={error} />
      {data.reason && <p className="notice error">{data.reason}</p>}
      <p className="muted">
        In an allowed app, an agent can read every open window, and you are asked before each press and each text.
        Browsers, terminals and system tools can never be allowed. An allowed app can still use the internet itself.
      </p>
      {data.allowed.map((program) => (
        <div className="tool-card" key={program}>
          <div className="tool-head"><strong>{program}</strong><span>Allowed</span></div>
          <div className="tool-actions">
            <button type="button" className="secondary" onClick={() => change(toolsApi.forbidProgram, program)}
              aria-label={`Take back: ${program}`}>Take back</button>
          </div>
        </div>
      ))}
      {!data.reason && (
        <details>
          <summary>Allow an app that is open now ({others.length})</summary>
          <button type="button" className="secondary" onClick={load}>Look again</button>
          {others.map(({ program, titles }) => (
            <div className="tool-card" key={program}>
              <div className="tool-head"><strong>{program}</strong><small>{titles.join(" · ")}</small></div>
              <div className="tool-actions">
                <button type="button" className="secondary" onClick={() => change(toolsApi.allowProgram, program)}
                  aria-label={`Allow: ${program}`}>Allow this app</button>
              </div>
            </div>
          ))}
        </details>
      )}
    </section>
  );
}
