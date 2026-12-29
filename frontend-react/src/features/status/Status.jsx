import { useEffect, useState } from "react";
import { api } from "../../api";
import SentryBadge from "./SentryBadge";

const gigabytes = (bytes) => (bytes / 1073741824).toFixed(2);

function GpuCard({ gpu }) {
  return (
    <section className="status-card">
      <h2>GPU status</h2>
      {gpu?.available ? (
        gpu.devices.map((device) => (
          <div className="gpu" key={device.index}>
            <strong>{device.name}</strong>
            <span>
              {gigabytes(device.used_bytes)} GB /{" "}
              {gigabytes(device.total_bytes)} GB
            </span>
            <progress value={device.usage_ratio} max="1" />
          </div>
        ))
      ) : (
        <p className="muted">No NVIDIA GPU detected or NVML is unavailable.</p>
      )}
    </section>
  );
}

export default function Status() {
  const [gpu, setGpu] = useState(null);
  const [models, setModels] = useState([]);

  useEffect(() => {
    Promise.all([api.gpu(), api.models()]).then(([gpuData, modelData]) => {
      setGpu(gpuData);
      setModels(modelData);
    });
  }, []);

  return (
    <div className="page panel">
      <header className="page-header">
        <div>
          <p className="eyebrow">SYSTEM STATUS</p>
          <h1>Know what is running.</h1>
          <p className="muted">Local hardware, inference engines, and air-gap telemetry.</p>
        </div>
      </header>
      <div className="status-grid">
        <GpuCard gpu={gpu} />
        <section className="status-card">
          <h2>Model engine</h2>
          <strong className="big-number">{models.length}</strong>
          <span className="muted">loaded models</span>
          {models.map((model) => (
            <div className="list-row" key={model.id}>
              <span>{model.id}</span>
              <small>{model.provider}</small>
            </div>
          ))}
        </section>
      </div>
      <section className="status-card">
        <h2>Network sentry</h2>
        <SentryBadge />
      </section>
    </div>
  );
}
