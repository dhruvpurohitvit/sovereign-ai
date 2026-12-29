import { useState } from "react";

const empty = { name: "", program: "", args: "", readable: "", writable: "", local_only: false };
const lines = (text) => text.split("\n").map((line) => line.trim()).filter(Boolean);

const fields = [
  ["program", "Program (full path)", false],
  ["args", "Arguments, one per line", true],
  ["readable", "Folders it may read, one per line (include the folder of its script)", true],
  ["writable", "Folders it may change, one per line", true],
];

// `onAdd` returns true when the server was put on the list.
export default function ServerForm({ onAdd }) {
  const [values, setValues] = useState(empty);
  const change = (key, value) => setValues((current) => ({ ...current, [key]: value }));

  async function submit(event) {
    event.preventDefault();
    const added = await onAdd({
      ...values,
      program: values.program.trim(),
      args: lines(values.args),
      readable: lines(values.readable),
      writable: lines(values.writable),
    });
    if (added) setValues(empty);
  }

  return (
    <form className="login-form" onSubmit={submit}>
      <label>
        Short name (small letters, digits, - and _)
        <input required pattern="[a-z0-9_\-]{1,32}" value={values.name} onChange={(e) => change("name", e.target.value)} />
      </label>
      {fields.map(([key, label, many]) => {
        const Field = many ? "textarea" : "input";
        return (
          <label key={key}>
            {label}
            <Field required={!many} spellCheck="false" value={values[key]} onChange={(e) => change(key, e.target.value)} />
          </label>
        );
      })}
      <label className="check-row">
        <input type="checkbox" checked={values.local_only} onChange={(e) => change("local_only", e.target.checked)} />
        Local only: nothing it returns was written by strangers
      </label>
      <p className="muted">
        Leave this off for mail, downloads or saved web pages. When it is off, tools that change files are switched off
        for the rest of an agent's run once this server has answered.
      </p>
      <button className="primary">Add, but do not start yet</button>
    </form>
  );
}
