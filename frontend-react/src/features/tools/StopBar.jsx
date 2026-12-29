import { useEffect, useState } from "react";
import ErrorNotice from "../../components/ErrorNotice";
import { toolsApi } from "./toolsApi";

// Stays at the top of every page while a tool server runs, and while tools are stopped.
export default function StopBar() {
  const [status, setStatus] = useState({ running: [], stopped: false });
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
    try {
      await action();
    } catch (requestError) {
      setError(requestError.message);
    }
    toolsApi.status().then(setStatus).catch(() => {});
  }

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
    </div>
  );
}
