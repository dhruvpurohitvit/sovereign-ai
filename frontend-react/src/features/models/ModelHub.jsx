import { useEffect, useState } from "react";
import { api } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";
import HubSearch from "./HubSearch";

const popularModels = [
  ["qwen2.5:3b", "Fast general-purpose assistant"],
  ["qwen2.5-coder:3b", "Code generation and debugging"],
  ["llama3.2:3b", "Lightweight reasoning model"],
  ["mistral:7b", "General reasoning model"],
  ["phi3:mini", "Compact high-performance model"],
];

export default function ModelHub() {
  const [models, setModels] = useState([]);
  const [downloaded, setDownloaded] = useState([]);
  const [notice, setNotice] = useState("");

  const refresh = () =>
    Promise.all([api.models(), api.downloadedModels()])
      .then(([active, disk]) => {
        setModels(active);
        setDownloaded(disk);
      })
      .catch((error) => setNotice(error.message));

  useEffect(() => {
    refresh();
  }, []);

  // Load or pull, then say what happened and re-read the lists.
  async function action(fn, message) {
    try {
      await fn();
      setNotice(message);
      refresh();
    } catch (error) {
      setNotice(error.message);
    }
  }

  return (
    <div className="page panel">
      <header className="page-header">
        <div>
          <p className="eyebrow">MODEL HUB</p>
          <h1>Manage local intelligence.</h1>
          <p className="muted">
            Search Hugging Face metadata, download weights, and inspect active engines.
          </p>
        </div>
        <button className="secondary" onClick={refresh}>
          Refresh
        </button>
      </header>
      <ErrorNotice error={notice} />
      <HubSearch setNotice={setNotice} />
      <section className="hub-section">
        <div className="section-heading">
          <h2>Active inference engines</h2>
          <span>{models.length} ready</span>
        </div>
        {models.map((model) => (
          <div className="list-row" key={model.id}>
            <strong>{model.id}</strong>
            <span>
              {model.provider} · {model.size}
            </span>
            <b>Ready</b>
          </div>
        ))}
      </section>
      <section className="hub-section">
        <div className="section-heading">
          <h2>Downloaded weights</h2>
          <span>{downloaded.length} files</span>
        </div>
        {downloaded.map((model) => (
          <div className="list-row" key={model.filename}>
            <strong>{model.filename}</strong>
            <span>
              {model.type} · {model.size}
            </span>
            <button
              onClick={() => action(() => api.loadModel(model.filename), `${model.filename} loaded into Ollama`)}
            >
              Load
            </button>
          </div>
        ))}
      </section>
      <section className="hub-section">
        <h2>Quick pull</h2>
        <div className="popular-grid">
          {popularModels.map(([name, description]) => (
            <button
              className="model-card pull"
              key={name}
              onClick={() => action(() => api.pullModel(name), `${name} pulled successfully`)}
            >
              <strong>{name}</strong>
              <small>{description}</small>
              <span>Pull model →</span>
            </button>
          ))}
        </div>
      </section>
    </div>
  );
}
