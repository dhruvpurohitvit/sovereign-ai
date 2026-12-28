import { useState } from "react";
import { api } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";
import AuthCard from "./AuthCard";

const emptyForm = { username: "", name: "", email: "", password: "", confirmation: "" };

export default function SignupPage({ onSignup, onBack, firstRun }) {
  const [form, setForm] = useState(emptyForm);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  // The props every input shares: its current value and how to change it.
  const field = (key) => ({
    value: form[key],
    onChange: (e) => setForm({ ...form, [key]: e.target.value }),
    required: true,
  });

  async function submit(event) {
    event.preventDefault();
    setError("");
    if (form.password !== form.confirmation) {
      setError("Passwords do not match.");
      return;
    }
    setBusy(true);
    try {
      const result = await api.signup(form.username, form.name, form.email, form.password);
      onSignup(result.user);
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <AuthCard>
      <p className="eyebrow">{firstRun ? "FIRST-TIME SETUP" : "CREATE ACCOUNT"}</p>
      <h1>{firstRun ? "Create the owner account." : "Set up your local workspace."}</h1>
      <p className="muted">
        {firstRun
          ? "There are no default passwords. This first account owns the workbench; after it exists, sign-up closes."
          : "Your account and preferences stay in the local backend database."}
      </p>
      <ErrorNotice error={error} />
      <form className="login-form" onSubmit={submit}>
        <label>Display name<input {...field("name")} autoComplete="name" /></label>
        <label>Email<input type="email" {...field("email")} autoComplete="email" /></label>
        <label>Username<input {...field("username")} autoComplete="username" /></label>
        <label>Password<input type="password" {...field("password")} autoComplete="new-password" minLength="8" /></label>
        <label>Confirm password<input type="password" {...field("confirmation")} autoComplete="new-password" /></label>
        <button className="primary" disabled={busy}>{busy ? "Creating account..." : "Create account"}</button>
      </form>
      {!firstRun && (
        <button className="text-button" style={{ marginTop: "1rem" }} onClick={onBack}>← Back</button>
      )}
    </AuthCard>
  );
}
