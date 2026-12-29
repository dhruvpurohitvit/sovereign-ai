import { useEffect, useState } from "react";
import { api } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";

export default function Projects() {
  const [projects, setProjects] = useState([]);
  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState("");

  const refresh = () => api.projects().then(setProjects).catch((e) => setError(e.message));

  useEffect(() => {
    refresh();
  }, []);

  async function create(event) {
    event.preventDefault();
    try {
      await api.createProject(name, description);
      setName("");
      setDescription("");
      refresh();
    } catch (e) {
      setError(e.message);
    }
  }

  return (
    <div className="page panel">
      <header className="page-header">
        <div>
          <p className="eyebrow">PROJECTS</p>
          <h1>Organize your work.</h1>
          <p className="muted">Keep sessions and tasks grouped for your team.</p>
        </div>
      </header>
      <ErrorNotice error={error} />
      <form className="project-form" onSubmit={create}>
        <input required value={name} onChange={(e) => setName(e.target.value)} placeholder="Project name" />
        <textarea value={description} onChange={(e) => setDescription(e.target.value)} placeholder="Description" />
        <button className="primary">Create project</button>
      </form>
      <section className="hub-section">
        <div className="section-heading">
          <h2>Active projects</h2>
          <span>{projects.length}</span>
        </div>
        {projects.length ? (
          projects.map((project) => (
            <article className="project-row" key={project.id}>
              <strong>{project.name}</strong>
              <small>{project.created_at?.slice(0, 10)}</small>
              <p>{project.description}</p>
            </article>
          ))
        ) : (
          <div className="empty-state compact">No projects created yet.</div>
        )}
      </section>
    </div>
  );
}
