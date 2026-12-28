import { useState } from "react";
import { api } from "../../api";

// Search Hugging Face and download a file from a result. Messages go to the page's notice.
export default function HubSearch({ setNotice }) {
  const [results, setResults] = useState([]);
  const [files, setFiles] = useState({});
  const [query, setQuery] = useState("Qwen");
  const [token, setToken] = useState("");
  const [loading, setLoading] = useState(false);

  async function search() {
    setLoading(true);
    setNotice("");
    try {
      setResults(await api.searchModels(query, token));
    } catch (error) {
      setNotice(error.message);
    } finally {
      setLoading(false);
    }
  }

  // known bug: this only loads, so the button that says "Hide files" does not hide them.
  async function toggleFiles(repoId) {
    try {
      setFiles({ ...files, [repoId]: await api.modelFiles(repoId, token) });
    } catch (error) {
      setNotice(error.message);
    }
  }

  async function startDownload(repoId, filename) {
    try {
      const result = await api.startDownload(repoId, filename, token);
      setNotice(`Download started: ${result.download_id}`);
    } catch (error) {
      setNotice(error.message);
    }
  }

  return (
    <>
      <section className="hub-section">
        <div className="search-line">
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Search models" />
          <button className="primary" onClick={search} disabled={loading}>
            Search hub
          </button>
        </div>
        <input
          value={token}
          onChange={(e) => setToken(e.target.value)}
          type="password"
          placeholder="Optional Hugging Face token"
        />
      </section>
      <div className="cards">
        {results.map((model) => (
          <article className="model-card" key={model.id}>
            <strong>{model.id}</strong>
            <small>
              {(model.downloads || 0).toLocaleString()} downloads · {model.likes || 0} likes ·{" "}
              {model.pipeline_tag || "model"}
            </small>
            <button className="secondary" onClick={() => toggleFiles(model.id)}>
              {files[model.id] ? "Hide files" : "View files"}
            </button>
            {files[model.id] && (
              <div className="file-list">
                {files[model.id].map((filename) => (
                  <div key={filename}>
                    <code>{filename}</code>
                    <button onClick={() => startDownload(model.id, filename)}>Download</button>
                  </div>
                ))}
              </div>
            )}
          </article>
        ))}
      </div>
    </>
  );
}
