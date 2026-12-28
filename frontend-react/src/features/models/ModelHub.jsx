import { useEffect, useState } from "react";
import { api } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";
import HubSearch from "./HubSearch";

// A speed is only shown when it was measured on this computer.
const speed = (model) =>
  model.tokens_per_second ? `${model.tokens_per_second.toFixed(0)} tokens/s, ${model.speed}` : model.speed;

export default function ModelHub() {
  const [models, setModels] = useState([]);
  const [downloaded, setDownloaded] = useState([]);
  const [choices, setChoices] = useState([]);
  const [notice, setNotice] = useState("");

  const refresh = () =>
    Promise.all([api.models(), api.downloadedModels(), api.modelPresets()])
      .then(([active, disk, { models: known }]) => {
        setModels(active);
        setDownloaded(disk);
        setChoices(known.filter((model) => !model.installed));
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
        <h2>Models for this computer</h2>
        <div className="popular-grid">
          {choices.map((model) => (
            <button
              className="model-card pull"
              key={model.tag}
              disabled={!model.fits}
              onClick={() => action(() => api.pullModel(model.tag), `${model.tag} pulled successfully`)}
            >
              <strong>{model.tag}</strong>
              <small>{model.why}</small>
              <small>
                {(model.download_bytes / 1e9).toFixed(1)} GB · {model.licence} · {speed(model)}
              </small>
              <span>{model.fits ? "Pull model →" : "Does not fit"}</span>
            </button>
          ))}
        </div>
      </section>
    </div>
  );
}
