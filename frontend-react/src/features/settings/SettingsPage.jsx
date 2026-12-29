import { useEffect, useState } from "react";
import { api } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";
import PasswordForm from "./PasswordForm";
import PreferenceSections from "./PreferenceSections";
import TableExamples from "./TableExamples";

const applyTheme = (theme) => {
  document.documentElement.dataset.theme = theme;
};

// The fields the server accepts; the range and number inputs hand back strings.
const toPayload = (form) => ({
  name: form.name,
  theme: form.theme,
  default_model: form.default_model,
  default_temperature: Number(form.default_temperature),
  default_num_ctx: Number(form.default_num_ctx),
  default_system_prompt: form.default_system_prompt,
  default_landing_page: form.default_landing_page,
  session_retention_days: Number(form.session_retention_days),
});

export default function SettingsPage({ onSettingsSaved }) {
  const [models, setModels] = useState([]);
  const [form, setForm] = useState(null);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);

  useEffect(() => {
    Promise.all([api.userSettings(), api.models()])
      .then(([settings, availableModels]) => {
        setForm(settings);
        setModels(availableModels);
        applyTheme(settings.theme);
      })
      .catch((requestError) => setError(requestError.message))
      .finally(() => setBusy(false));
  }, []);

  const update = (key, value) => setForm((current) => ({ ...current, [key]: value }));

  // Both forms report through the same two notices.
  async function submitting(request) {
    setMessage("");
    setError("");
    try {
      setMessage(await request());
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  function saveSettings(event) {
    event.preventDefault();
    submitting(async () => {
      const saved = await api.updateUserSettings(toPayload(form));
      setForm(saved);
      applyTheme(saved.theme);
      onSettingsSaved(saved);
      return "Settings saved.";
    });
  }

  if (busy || !form) return <div className="page panel"><div className="loader">Loading settings...</div></div>;

  return (
    <div className="page panel settings-page">
      <header className="page-header">
        <div>
          <p className="eyebrow">SETTINGS</p>
          <h1>Your local workspace.</h1>
          <p className="muted">Preferences are stored in the backend database for your account.</p>
        </div>
      </header>
      {message && <div className="notice success">{message}</div>}
      <ErrorNotice error={error} />
      <form className="settings-form" onSubmit={saveSettings}>
        <PreferenceSections form={form} update={update} models={models} />
        <button className="primary" type="submit">Save settings</button>
      </form>
      <TableExamples submitting={submitting} />
      <PasswordForm submitting={submitting} />
    </div>
  );
}
