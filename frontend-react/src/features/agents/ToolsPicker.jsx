// "Use tools" for the next message only. Which tools really run is decided by the server and the owner's Tools page.
const agents = [
  ["", "No tools"],
  ["auto", "Use tools: choose for me"],
  ["Document", "Use tools: my documents"],
  ["File", "Use tools: files of this chat"],
  ["Data", "Use tools: tables (CSV)"],
  ["Code", "Use tools: run Python"],
  ["Connected", "Use tools: connected tools"],
  ["Desktop", "Use tools: apps on the host's computer"],
];

export default function ToolsPicker({ value, onChange }) {
  return (
    <select
      className={`tools-picker ${value ? "on" : ""}`}
      value={value}
      onChange={(e) => onChange(e.target.value)}
      aria-label="Use tools for this message"
      title="Lets the model look things up step by step for this one message. Each tool needs a grant from the owner."
    >
      {agents.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </select>
  );
}
