import { useCallback, useEffect, useState } from "react";
import ErrorNotice from "../../components/ErrorNotice";
import { toolsApi } from "./toolsApi";

// The switch for desktop control, off until the owner turns it on, and the apps it may use.
export default function DesktopApps({ onSwitch }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const load = useCallback(() => toolsApi.desktop().then(setData).catch((e) => setError(e.message)), []);
  useEffect(() => {
    load();
  }, [load]);

  async function change(request) {
    setError("");
    await request.catch((e) => setError(e.message));
    await load();
  }

  if (!data) return <ErrorNotice error={error} />;
  const others = data.open.filter(({ key }) => !data.allowed.some((app) => app.key === key));
  return (
    <section className="hub-section">
      <h2>Let the AI use apps on this computer</h2>
      <ErrorNotice error={error} />
      {data.reason && <p className="notice error">{data.reason}</p>}
      <button type="button" role="switch" aria-checked={data.on} disabled={Boolean(data.reason)}
        className={`big-switch ${data.on ? "on" : ""}`}
        onClick={() => change(toolsApi.switchDesktop(!data.on).then(onSwitch))}>
        <span className="knob" aria-hidden="true" />
        {data.on ? "On" : "Off"}
      </button>
      <p className="muted">
        Works only in the apps you allow here. Your own browsers, terminals and system settings can never be allowed, and Wi-Fi,
        Bluetooth, the firewall and shutting down stay out of reach in every app. An allowed app can still use the internet itself.
      </p>
      {data.on && data.allowed.map(({ key, program, risky_only: riskyOnly }) => (
        <div className="tool-card" key={key}>
          <div className="tool-head"><strong>{program}</strong></div>
          <div className="tool-actions">
            <label>
              Ask me before
              <select value={riskyOnly ? "risky" : "all"}
                onChange={(e) => change(toolsApi.allowApp(key, e.target.value === "risky"))}>
                <option value="all">every action</option>
                <option value="risky">risky actions only (not for search, play or digits)</option>
              </select>
            </label>
            <button type="button" className="secondary" onClick={() => change(toolsApi.forbidApp(key))}
              aria-label={`Take back: ${program}`}>Take back</button>
          </div>
        </div>
      ))}
      {data.on && (
        <details open={!data.allowed.length}>
          <summary>Allow an app that is open now ({others.length})</summary>
          <button type="button" className="secondary" onClick={load}>Look again</button>
          {others.map(({ key, program, titles }) => (
            <div className="tool-card" key={key}>
              <div className="tool-head"><strong>{program}</strong><small>{titles.join(" · ")}</small></div>
              <div className="tool-actions">
                <button type="button" className="secondary" onClick={() => change(toolsApi.allowApp(key))}
                  aria-label={`Allow: ${program}`}>Allow this app</button>
              </div>
            </div>
          ))}
        </details>
      )}
    </section>
  );
}
