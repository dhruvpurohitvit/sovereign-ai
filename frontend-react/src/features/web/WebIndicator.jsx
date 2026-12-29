import { useEffect, useState } from "react";
import { announceChange, useWebStatus, web } from "./useWeb";

const timeLeft = (seconds) =>
  seconds >= 3600
    ? `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min`
    : `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;

// A bar on every page for as long as web search is on.
export default function WebIndicator() {
  const status = useWebStatus();
  const [now, setNow] = useState(() => Date.now());
  const [error, setError] = useState("");

  useEffect(() => {
    if (!status?.on) return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [status?.on]);

  // Counted from the server's number, so a wrong clock on this device does not matter.
  const passed = status ? Math.max(0, Math.floor((now - status.loadedAt) / 1000)) : 0;
  const seconds = status?.on ? Math.max(0, status.seconds_left - passed) : 0;

  useEffect(() => {
    if (status?.on && seconds === 0) announceChange();
  }, [status?.on, seconds]);

  if (!status?.on) return null;

  async function turnOff() {
    setError("");
    try {
      await web.turnOff();
    } catch (requestError) {
      setError(requestError.message);
    }
    announceChange();
  }

  return (
    <div className="web-indicator" role="status">
      <strong>🌐 Web search is on</strong>
      {/* Not announced: a screen reader would read out every second. */}
      <span aria-hidden="true">{timeLeft(seconds)} left</span>
      <span>Texts you approve are sent to {status.host}.</span>
      {error && <span>{error}</span>}
      {status.can_switch && <button type="button" className="secondary" onClick={turnOff}>Turn off</button>}
    </div>
  );
}
