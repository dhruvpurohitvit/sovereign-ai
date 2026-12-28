import { useState } from "react";
import { api } from "../../api";

const emptyPasswords = { currentPassword: "", newPassword: "" };

export default function PasswordForm({ submitting }) {
  const [passwords, setPasswords] = useState(emptyPasswords);
  const bind = (key) => ({
    value: passwords[key],
    onChange: (event) => setPasswords({ ...passwords, [key]: event.target.value }),
    required: true,
  });

  function changePassword(event) {
    event.preventDefault();
    submitting(async () => {
      await api.changePassword(passwords.currentPassword, passwords.newPassword);
      setPasswords(emptyPasswords);
      return "Password changed. Your current session remains active.";
    });
  }

  return (
    <form className="settings-section password-section" onSubmit={changePassword}>
      <div>
        <h2>Change password</h2>
        <p className="muted">Your new password is hashed by the backend and never returned to the browser.</p>
      </div>
      <label>Current password<input type="password" autoComplete="current-password" {...bind("currentPassword")} /></label>
      <label>New password<input type="password" autoComplete="new-password" minLength="8" {...bind("newPassword")} /></label>
      <button className="secondary" type="submit">Change password</button>
    </form>
  );
}
