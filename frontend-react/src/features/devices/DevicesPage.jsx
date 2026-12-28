import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";
import PairCard from "./PairCard";

// Connect a phone by QR code; see and revoke signed-in devices.
export default function DevicesPage() {
  const [devices, setDevices] = useState([]);
  const [roles, setRoles] = useState(null);
  const [error, setError] = useState("");

  // Stable, because the pairing countdown depends on it and must not restart when this page re-renders.
  const loadDevices = useCallback(
    () => api.devices().then((data) => setDevices(data.devices || [])).catch((e) => setError(e.message)),
    [],
  );

  useEffect(() => {
    loadDevices();
    api.modelRoles().then(setRoles).catch(() => {});
  }, [loadDevices]);

  async function revoke(id) {
    try {
      await api.revokeDevice(id);
      loadDevices();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  return (
    <main className="page panel">
      <header className="page-header">
        <div>
          <p className="eyebrow">REMOTE CONTROL</p>
          <h1>Use it from your phone.</h1>
          <p className="muted">
            Your phone sends the question or photo; this computer's GPU does the work. Nothing goes to the cloud.
          </p>
        </div>
      </header>
      <ErrorNotice error={error} />

      <PairCard onClose={loadDevices} setError={setError} />

      <section>
        <div className="section-heading">
          <h2>Signed-in devices</h2>
          <span>{devices.length}</span>
        </div>
        {devices.map((device) => (
          <div className="artifact" key={device.id}>
            <div>
              <strong>{device.name}{device.current ? " (this device)" : ""}</strong>
              <small>Last active {device.last_seen_at ? new Date(device.last_seen_at).toLocaleString() : "unknown"}</small>
            </div>
            {!device.current && (
              <button className="secondary" onClick={() => revoke(device.id)}>Sign out</button>
            )}
          </div>
        ))}
      </section>

      {roles && (
        <section>
          <div className="section-heading">
            <h2>Models on this computer</h2>
            <span>{roles.tier} tier</span>
          </div>
          <p className="muted">{roles.tier_note}</p>
          {Object.entries(roles.models).map(([role, model]) => (
            <div className="artifact" key={role}>
              <div><strong>{role}</strong><small>{model}</small></div>
            </div>
          ))}
        </section>
      )}
    </main>
  );
}
