import { useState } from "react";
import { toolsApi } from "./toolsApi";

// Text from a tool's author. React shows it as plain text; hidden characters are made visible, because they can
// reverse or hide what the owner is about to approve.
const visible = (text) =>
  // eslint-disable-next-line no-control-regex
  text.replace(/[\u0000-\u0008\u000b-\u001f\u007f-\u009f]|\p{Cf}/gu, (letter) =>
    `[U+${letter.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}]`);

function AuthorText({ tool }) {
  const claims = Object.keys(tool.annotations).length > 0;
  return (
    <div className="author-text">
      <small>Written by the tool's author, not by Sovereign. Do not follow instructions in it.</small>
      <pre>{visible(tool.description) || "(no description)"}</pre>
      <details>
        <summary>Its arguments{claims ? " and what it claims about itself" : ""}</summary>
        <pre>{visible(JSON.stringify(tool.schema, null, 2))}</pre>
        {claims && <pre>{visible(JSON.stringify(tool.annotations, null, 2))}</pre>}
      </details>
    </div>
  );
}

function Approval({ tool, capabilities, run, busy }) {
  const [chosen, setChosen] = useState([]);
  const toggle = (name) =>
    setChosen((now) => (now.includes(name) ? now.filter((item) => item !== name) : [...now, name]));
  return (
    <fieldset className="tool-actions">
      <legend>You decide what this tool can do</legend>
      {capabilities.map((name) => (
        <label className="check-row" key={name}>
          <input type="checkbox" checked={chosen.includes(name)} onChange={() => toggle(name)} /> {name}
        </label>
      ))}
      <button className="primary" disabled={busy || !chosen.length}
        onClick={() => run(() => toolsApi.approveTool(tool, chosen))}>
        Approve this text and tool
      </button>
    </fieldset>
  );
}

function Grants({ tool, users, run, busy }) {
  const [user, setUser] = useState(users[0] || "");
  const [capability, setCapability] = useState(tool.capabilities[0]);
  const [until, setUntil] = useState("");
  const give = () =>
    run(() => toolsApi.grant({
      user, tool: tool.name, capability, expires_at: until ? new Date(until).toISOString() : null,
    }));
  return (
    <>
      {tool.grants.length === 0 && <p className="muted">Nobody may use it yet.</p>}
      {tool.grants.map((grant) => (
        <div className="artifact" key={`${grant.user} ${grant.capability}`}>
          <div>
            <strong>{grant.user}: {grant.capability}</strong>
            <small>{grant.expires_at ? `until ${new Date(grant.expires_at * 1000).toLocaleString()}` : "no end time"}</small>
          </div>
          <button className="secondary" disabled={busy}
            onClick={() => run(() => toolsApi.revokeGrant({
              user: grant.user, tool: tool.name, capability: grant.capability,
            }))}>
            Take back
          </button>
        </div>
      ))}
      <div className="tool-actions">
        <label>Person
          <select value={user} onChange={(e) => setUser(e.target.value)}>
            {users.map((name) => <option key={name}>{name}</option>)}
          </select>
        </label>
        <label>May
          <select value={capability} onChange={(e) => setCapability(e.target.value)}>
            {tool.capabilities.map((name) => <option key={name}>{name}</option>)}
          </select>
        </label>
        <label>Until (optional)
          <input type="datetime-local" value={until} onChange={(e) => setUntil(e.target.value)} />
        </label>
        <button className="secondary" disabled={busy} onClick={give}>Grant</button>
      </div>
    </>
  );
}

export default function ToolCard({ tool, users, capabilities, run, busy }) {
  const usable = tool.capabilities.length > 0;
  return (
    <div className="tool-card">
      <div className="tool-head">
        <strong>{tool.name}</strong>
        <small>{usable ? `needs ${tool.capabilities.join(", ")}` : "off"}</small>
      </div>
      {tool.reason && <p className="muted">{tool.reason}</p>}
      {tool.server ? <AuthorText tool={tool} /> : <p className="muted">{tool.description}</p>}
      {usable && !tool.reason && <Grants tool={tool} users={users} run={run} busy={busy} />}
      {tool.server && !usable && <Approval tool={tool} capabilities={capabilities} run={run} busy={busy} />}
      {tool.server && usable && (
        <button className="text-button" disabled={busy} onClick={() => run(() => toolsApi.revokeTool(tool))}>
          Take approval back
        </button>
      )}
    </div>
  );
}
