export default function ErrorNotice({ error }) {
  if (!error) return null;
  const message =
    typeof error === "object" ? error.message || error.detail || JSON.stringify(error) : String(error);
  return <div className="notice error">{message}</div>;
}
