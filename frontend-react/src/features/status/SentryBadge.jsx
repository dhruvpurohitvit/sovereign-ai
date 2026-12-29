import { useEffect, useState } from "react";
import { api } from "../../api";

export default function SentryBadge() {
  const [status, setStatus] = useState(null);
  useEffect(() => {
    api.sentry().then(setStatus).catch(() => setStatus(null));
  }, []);

  if (!status) return <span className="muted">Unavailable</span>;
  return (
    <div className={status.airgapped ? "secure" : "warning"}>
      <span>{status.airgapped ? "● No outside connections" : "● External traffic detected"}</span>
      <small>{status.external_socket_count} external sockets</small>
    </div>
  );
}
