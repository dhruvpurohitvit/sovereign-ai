import { useCallback, useEffect, useState } from "react";
import ErrorNotice from "../../components/ErrorNotice";
import DesktopApps from "./DesktopApps";
import ServerCard from "./ServerCard";
import ServerForm from "./ServerForm";
import ToolCard from "./ToolCard";
import { toolsApi } from "./toolsApi";

// What agents may use, and for whom. Owner only.
export default function ToolsPage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => toolsApi.overview().then(setData).catch((e) => setError(e.message)), []);
  useEffect(() => {
    load();
  }, [load]);

  async function run(action) {
    setError("");
    setBusy(true);
    let answer = null;
    try {
      answer = await action();
    } catch (requestError) {
      setError(requestError.message);
    }
    await load(); // also after an error: a changed tool was just switched off
    setBusy(false);
    return answer;
  }

  return (
    <main className="page panel">
      <header className="page-header">
        <div>
          <p className="eyebrow">TOOLS</p>
          <h1>Decide what agents may use.</h1>
          <p className="muted">Nothing is allowed until you grant it to a person. Every use is written to the audit log.</p>
        </div>
      </header>
      <ErrorNotice error={error} />
      {data && (
        <>
          <DesktopApps onSwitch={load} />
          <section className="hub-section">
            <h2>Tools</h2>
            {data.tools.map((tool) => (
              // A new key after every approval, so that no choice made for the old version stays on screen.
              <ToolCard key={`${tool.name} ${tool.seen} ${tool.capabilities}`} tool={tool} users={data.users}
                capabilities={data.capabilities} run={run} busy={busy} />
            ))}
          </section>
          <section className="hub-section">
            <h2>Tool servers from other people (MCP)</h2>
            {!data.third_party.allowed && <p className="notice error">{data.third_party.reason}</p>}
            {data.servers.map((server) => (
              <ServerCard key={server.name} server={server} run={run} busy={busy} />
            ))}
            <details>
              <summary>Add a server that is installed on this computer</summary>
              <ServerForm onAdd={async (values) => Boolean(await run(() => toolsApi.addServer(values)))} />
            </details>
          </section>
        </>
      )}
    </main>
  );
}
