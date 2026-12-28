import { useState } from "react";
import { api } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";
import AuthCard from "./AuthCard";

export default function LoginPage({ onLogin, onBack, notice }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(notice || "");
  const [busy, setBusy] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const result = await api.login(username, password);
      if (!result.user) {
        throw new Error("Server returned an empty user. Please try again.");
      }
      onLogin(result.user);
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthCard>
      <p className="eyebrow">SECURE WORKBENCH</p>
      <h1>Sign in to your local workspace.</h1>
      <p className="muted">
        Your session is protected by an HTTP-only server cookie, and repeated wrong passwords
        are locked out for a few minutes.
      </p>
      <ErrorNotice error={error} />
      <form className="login-form" onSubmit={submit}>
        <label>
          Username
          <input value={username} onChange={(e) => setUsername(e.target.value)} autoComplete="username" required />
        </label>
        <label>
          Password
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
            required
          />
        </label>
        <button className="primary" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
      {onBack && (
        <button className="text-button" style={{ marginTop: "1rem" }} onClick={onBack}>
          ← Back
        </button>
      )}
    </AuthCard>
  );
}
