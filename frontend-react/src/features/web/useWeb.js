import { useEffect, useState } from "react";
import "./web.css";
import { request } from "../../api";

const json = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const web = {
  status: () => request("/web/status"),
  turnOn: (minutes) => request("/web/switch", json("POST", { minutes })),
  turnOff: () => request("/web/switch", { method: "DELETE" }),
  chat: (sessionId) => request(`/web/chats/${encodeURIComponent(sessionId)}`),
  propose: (sessionId, kind, text) => request("/web/proposals", json("POST", { session_id: sessionId, kind, text })),
  approve: (id) => request(`/web/proposals/${encodeURIComponent(id)}/approve`, { method: "POST" }),
  reject: (id) => request(`/web/proposals/${encodeURIComponent(id)}`, { method: "DELETE" }),
};

const changed = "sovereign-web-changed";
export const announceChange = () => window.dispatchEvent(new Event(changed));

// The state of web search, or null when it does not exist for this person (the server answers 404).
export function useWebStatus() {
  const [status, setStatus] = useState(null);
  useEffect(() => {
    let mounted = true;
    const load = () => web.status().then(
      (found) => mounted && setStatus({ ...found, loadedAt: Date.now() }),
      // After any other failure the last state stays: the bar must not vanish while web search may still be on.
      (error) => mounted && error.message === "Not Found" && setStatus(null),
    );
    load();
    const timer = window.setInterval(load, 20000);
    window.addEventListener(changed, load);
    return () => {
      mounted = false;
      window.clearInterval(timer);
      window.removeEventListener(changed, load);
    };
  }, []);
  return status;
}
