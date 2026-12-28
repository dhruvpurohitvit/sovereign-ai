import { useEffect, useState } from "react";
import { api } from "../../api";

const roleLabel = (role) => (role === "general" ? "chat" : role === "coder" ? "code" : "photos");

// Shows everyone, guests included, that answers are made on the host's laptop
// and that the server cannot reach the internet (backend/egress.py).
export default function PrivacyBadge() {
  const [info, setInfo] = useState(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    api.privacy().then(setInfo).catch(() => setInfo(null));
  }, []);
  if (!info) return <span className="status-dot">Backend connected</span>;
  return (
    <div className="privacy-badge">
      <button type="button" className={`status-dot ${info.firewall_on ? "" : "warn"}`} onClick={() => setOpen(!open)}>
        {info.firewall_on ? "🔒 Private: answered on the host's laptop" : "Answered on the host's laptop"}
      </button>
      {open && (
        <div className="privacy-pop">
          <p>{info.statement}</p>
          <ul>
            {Object.entries(info.models || {}).map(([role, model]) => (
              <li key={role}><strong>{roleLabel(role)}</strong>: {model} (local)</li>
            ))}
            <li>Cloud AI services used: none</li>
            <li>Blocked outbound attempts: {info.blocked_attempts}</li>
          </ul>
        </div>
      )}
    </div>
  );
}
