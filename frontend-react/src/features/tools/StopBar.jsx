import { useEffect, useState } from "react";
import ErrorNotice from "../../components/ErrorNotice";
import DesktopAsk from "./DesktopAsk";
import { toolsApi } from "./toolsApi";

// Stays at the top of every page while a tool server or desktop control runs, and while
// tools are stopped. Asks before each desktop action.
export default function StopBar() {
  const [status, setStatus] = useState({ running: [], stopped: false, asking: [] });
  const [error, setError] = useState("");

  useEffect(() => {
    // When this fails, the last state stays: better a button too many than one too few.
    const refresh = () => toolsApi.status().then(setStatus).catch(() => {});
    refresh();
    const timer = setInterval(refresh, 3000);
    return () => clearInterval(timer);
  }, []);

  async function run(action) {
    setError("");
    let worked = true;
    try {
      await action();
    } catch (requestError) {
      setError(requestError.message);
      worked = false;
    }
    toolsApi.status().then(setStatus).catch(() => {});
    return worked;
  }

  const ask = !status.stopped && status.asking[0];
  if (!status.stopped && status.running.length === 0 && !error) return null;
  return (
    <div className="stop-bar" role="region" aria-label="Emergency stop">
      {status.stopped ? (
        <>
          <span role="status">All tool programs are stopped, and none can start.</span>
          <button className="secondary" onClick={() => run(toolsApi.resume)}>Allow tools again</button>
        </>
      ) : (
        <>
          <span role="status">Running: {status.running.join(", ") || "nothing"}</span>
          <button className="stop-button" onClick={() => run(toolsApi.stop)}>Stop all tools now</button>
        </>
      )}
      <ErrorNotice error={error} />
      {ask && <DesktopAsk key={ask.id} ask={ask} onDecide={(allow) => run(() => toolsApi.decide(ask.id, allow))}
        onStop={() => run(toolsApi.stop)} />}
    </div>
  );
}
