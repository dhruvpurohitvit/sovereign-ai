import { api } from "../../api";

export default function ArtifactList({ artifacts, sessionId }) {
  if (!artifacts.length) return null;
  return (
    <section className="artifacts">
      <div className="section-heading">
        <h2>Generated artifacts</h2>
        <span>{artifacts.length} files</span>
      </div>
      {artifacts.map((artifact) => (
        <div className="artifact" key={`${artifact.id}-${artifact.file_name}`}>
          <div>
            <strong>{artifact.file_name}</strong>
            <small>{artifact.file_type}</small>
          </div>
          <a className="secondary" href={api.downloadUrl(sessionId, artifact.file_name)}>
            Download
          </a>
        </div>
      ))}
    </section>
  );
}
