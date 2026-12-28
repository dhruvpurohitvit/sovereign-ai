import { useEffect, useState } from "react";
import { api } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";
import HubSearch from "./HubSearch";

// A speed is only shown when it was measured on this computer.
const speed = (model) =>
  model?.tokens_per_second ? `${model.tokens_per_second.toFixed(0)} tokens/s, measured here` : "not measured yet";
const PRESET_NAMES = { fast: "Fast", balanced: "Balanced", smartest: "Smartest" };

export default function ModelHub() {
  const [models, setModels] = useState([]);
  const [downloaded, setDownloaded] = useState([]);
  const [known, setKnown] = useState([]);
  const [presets, setPresets] = useState([]);
  const [notice, setNotice] = useState("");

  const refresh = () =>
    // Each list stands alone: when one cannot be read, the others still show.
    Promise.allSettled([api.models(), api.downloadedModels(), api.modelPresets()]).then(
      ([active, disk, computer]) => {
        if (active.status === "fulfilled") setModels(active.value);
        if (disk.status === "fulfilled") setDownloaded(disk.value);
        if (computer.status === "fulfilled") {
          setKnown(computer.value.models);
          setPresets(Object.values(computer.value.presets));
        }
        const failed = [active, disk, computer].find((answer) => answer.status === "rejected");
        if (failed) setNotice(failed.reason.message);
      }
    );

  const find = (tag) => known.find((model) => model.tag === tag);
  const pull = (tag) => action(() => api.pullModel(tag), `${tag} pulled successfully`);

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
              {find(model.id) && ` · ${speed(find(model.id))}`}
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
        <h2>Presets for this computer</h2>
        <div className="popular-grid">
          {presets.map((preset) => (
            <div className="model-card" key={preset.name}>
              <strong>
                {PRESET_NAMES[preset.name]}: {preset.model}
              </strong>
              <small>{preset.why}</small>
              <small>{speed(find(preset.model))}</small>
              {preset.needs_measuring && <small>Until it is measured, {preset.until_measured} is used.</small>}
            </div>
          ))}
        </div>
      </section>
      <section className="hub-section">
        <h2>Models for this computer</h2>
        <div className="popular-grid">
          {known.filter((model) => !model.installed).map((model) => (
            <button
              className="model-card pull"
              key={model.tag}
              disabled={!model.fits}
              onClick={() => pull(model.tag)}
            >
              <strong>{model.tag}</strong>
              <small>{model.why}</small>
              <small>
                {(model.download_bytes / 1e9).toFixed(1)} GB · {model.licence} · {speed(model)}
              </small>
              {model.needs_ollama && <small>Needs Ollama {model.needs_ollama} or newer</small>}
              <span>{model.fits ? "Pull model →" : "Does not fit"}</span>
            </button>
          ))}
        </div>
      </section>
    </div>
  );
}
