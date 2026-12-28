// The fields of the settings form, grouped as they appear on screen.
export default function PreferenceSections({ form, update, models }) {
  const bind = (key) => ({ value: form[key], onChange: (event) => update(key, event.target.value) });
  // Text fields may be missing on an account; keep the input controlled.
  const bindText = (key) => ({ ...bind(key), value: form[key] || "" });

  return (
    <>
      <section className="settings-section">
        <div><h2>Profile</h2><p className="muted">This name appears in the workbench header.</p></div>
        <label>Display name<input {...bindText("name")} required /></label>
      </section>
      <section className="settings-section">
        <div><h2>Appearance</h2><p className="muted">Choose how the workbench looks on this account.</p></div>
        <label>
          Theme
          <select {...bind("theme")}>
            <option value="dark">Dark</option>
            <option value="light">Light</option>
            <option value="system">System</option>
          </select>
        </label>
      </section>
      <section className="settings-section">
        <div><h2>Chat defaults</h2><p className="muted">These values are applied when a new workbench session opens.</p></div>
        <label>
          Default model
          <select {...bind("default_model")}>
            <option value="auto">Auto-detect</option>
            {models.map((model) => <option key={model.id} value={model.id}>{model.id}</option>)}
          </select>
        </label>
        <label>
          Default temperature<output>{form.default_temperature}</output>
          <input type="range" min="0" max="2" step="0.1" {...bind("default_temperature")} />
        </label>
        <label>
          Default context window<output>{form.default_num_ctx}</output>
          <input type="range" min="2048" max="32768" step="1024" {...bind("default_num_ctx")} />
        </label>
        <label>Default system prompt<textarea {...bindText("default_system_prompt")} /></label>
      </section>
      <section className="settings-section">
        <div><h2>Workspace</h2><p className="muted">Choose where you return after signing in and how long sessions are retained.</p></div>
        <label>
          Default landing page
          <select {...bind("default_landing_page")}>
            <option value="chat">Workbench</option>
            <option value="models">Model Hub</option>
            <option value="projects">Projects</option>
            <option value="status">System Status</option>
            <option value="settings">Settings</option>
          </select>
        </label>
        <label>Session retention (days)<input type="number" min="1" max="3650" {...bind("session_retention_days")} /></label>
      </section>
    </>
  );
}
