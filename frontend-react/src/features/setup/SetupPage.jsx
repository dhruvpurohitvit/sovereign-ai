import { useCallback, useEffect, useState } from "react";
import { request } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";

const BASE = "/admin/setup";
const send = (path, body, method = "POST") =>
  request(BASE + path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });

const size = (megabytes) => (megabytes < 1000 ? `${megabytes} MB` : `${(megabytes / 1000).toFixed(1)} GB`);

/** The owner's switches: which database, and where code runs. */
export default function SetupPage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState("");

  const load = useCallback(() => request(BASE).then(setData), []);
  useEffect(() => {
    load().catch((e) => setError(e.message));
  }, [load]);

  const downloading = data?.voice.downloading || data?.code.languages.some((one) => one.downloading);
  useEffect(() => {
    if (!downloading) return undefined;
    const timer = setInterval(() => load().catch(() => {}), 3000);
    return () => clearInterval(timer);
  }, [downloading, load]);

  // One action at a time. It returns the sentence to show.
  async function run(doing, action) {
    setBusy(doing);
    setError("");
    setMessage("");
    try {
      setMessage((await action()) || "");
    } catch (e) {
      setError(e.message);
    }
    await load().catch(() => {});
    setBusy("");
  }

  return (
    <main className="page panel">
      <header className="page-header">
        <div>
          <p className="eyebrow">SET-UP</p>
          <h1>Choose what Sovereign runs on.</h1>
          <p className="muted">Everything here stays on this computer. Only you, the owner, can see this page.</p>
        </div>
      </header>
      <div role="status" style={{ position: "sticky", top: 8, zIndex: 2, background: "var(--panel)" }}>
        <ErrorNotice error={error} />
        {busy ? <p className="notice">{busy}</p> : message && <p className="notice">{message}</p>}
      </div>
      {data && <Database data={data} run={run} busy={Boolean(busy)} />}
      {data && <Code data={data} run={run} busy={Boolean(busy)} />}
      {data && <Voice voice={data.voice} run={run} busy={Boolean(busy)} />}
    </main>
  );
}

function Switch({ on, label, ...rest }) {
  return (
    <button type="button" role="switch" aria-checked={on} className={`big-switch ${on ? "on" : ""}`} {...rest}>
      <span className="knob" aria-hidden="true" />
      {label}
    </button>
  );
}

function Database({ data, run, busy }) {
  const { database, here } = data;
  const postgres = database.kind === "postgresql";
  const [open, setOpen] = useState(false);
  const [link, setLink] = useState("");
  const [password, setPassword] = useState("");
  const [port, setPort] = useState("5432");
  const locked = busy || !here;

  function connect(event) {
    event.preventDefault();
    run("Connecting and copying your data. This can take a minute…", async () => {
      const body = link.trim() ? { link } : { password, port: Number(port) };
      const { rows } = await send("/database/postgresql", body);
      setLink("");
      setPassword("");
      setOpen(false);
      return `PostgreSQL is in use now. ${rows} rows were copied, read back and compared.`;
    });
  }

  function back() {
    run("Copying your data back…", async () => {
      const { rows } = await send("/database/sqlite");
      return `SQLite is in use now. ${rows} rows were copied, read back and compared.`;
    });
  }

  function deleteOld() {
    if (!window.confirm("Delete the old copy for good? The database in use now keeps everything.")) return;
    run("Deleting the old copy…", async () => {
      await send("/database/old-copy", {}, "DELETE");
      return "The old copy is deleted.";
    });
  }

  return (
    <section className="hub-section" style={{ overflowWrap: "anywhere" }}>
      <h2>Database</h2>
      <p className="muted">
        Where chats, accounts and settings are kept. SQLite is one file and needs nothing: right for most people. PostgreSQL
        is a database program you have installed on this computer.
      </p>
      <Switch on={postgres} disabled={locked} label={postgres ? "PostgreSQL is on" : open ? "PostgreSQL: connect below" : "PostgreSQL is off (SQLite in use)"}
        onClick={postgres ? back : () => setOpen(!open)} />
      <p className="muted">In use: {database.place}</p>
      {!here && <p className="notice">To change the database, open this page on the computer Sovereign runs on.</p>}
      {database.warning && <p className="notice">{database.warning}</p>}
      {open && !postgres && (
        <form className="tool-card" onSubmit={connect}>
          <label>
            Password of PostgreSQL (the one chosen when PostgreSQL was installed)
            <input type="password" autoComplete="off" value={password} disabled={Boolean(link)}
              onChange={(e) => setPassword(e.target.value)} />
          </label>
          <small>Used once, to make a user and a database only for Sovereign. It is not kept.</small>
          <label>
            Or paste a server link
            <input type="password" autoComplete="off" placeholder="postgresql://user:password@localhost:5432/database" value={link}
              onChange={(e) => setLink(e.target.value)} />
          </label>
          <details>
            <summary>Another port</summary>
            <label>Port<input type="number" min="1" max="65535" value={port} onChange={(e) => setPort(e.target.value)} /></label>
          </details>
          <div className="tool-actions">
            <button type="submit" className="primary" disabled={locked || !(password || link)}>Connect</button>
          </div>
        </form>
      )}
      {database.old_copy && (
        <div className="tool-card">
          <span>
            A copy from before the change is still kept in {database.old_copy}. Chats you delete now stay in that copy until you
            delete it.
          </span>
          <div className="tool-actions">
            <button type="button" className="secondary" disabled={locked} onClick={deleteOld}>Delete the old copy</button>
          </div>
        </div>
      )}
    </section>
  );
}

function Voice({ voice, run, busy }) {
  function toggle() {
    if (!voice.on && !voice.ready && !window.confirm(`Voice needs a speech program and a model, about ${size(voice.megabytes)} once. Download them?`)) return;
    run("Saving…", () => send("/voice", { on: !voice.on }).then(() => ""));
  }
  const text = voice.downloading ? "Downloading…" : voice.on && voice.ready ? "Ready. Open the Workbench and press Voice in the message box." : "";
  return (
    <section className="hub-section">
      <h2>Voice</h2>
      <p className="muted">
        Speak instead of typing, and hear the answer. Your voice is turned into text on this computer, by a program without any
        network, and is not kept. A risky action in an app still needs your click.
      </p>
      <Switch on={voice.on} disabled={busy || voice.downloading || Boolean(voice.refusal)} label={voice.on ? "Voice is on" : "Voice is off"} onClick={toggle} />
      <p className="muted" role="status">{voice.refusal || text}</p>
      {voice.problem && <p className="notice error">{voice.problem}</p>}
    </section>
  );
}

const DOCKER = {
  running: "Docker is running.",
  stopped: "Docker is closed. Sovereign opens it when code is to run.",
  missing: "Docker is not installed. Get Docker Desktop from docker.com, then switch this on.",
};

function Code({ data, run, busy }) {
  const { code, runs } = data;
  const docker = code.run_code === "docker";

  function choose(next) {
    run(next === "docker" ? "Opening Docker. The first time can take two minutes…" : "Saving…", async () => {
      const { problem } = await send("/code", { run_code: next });
      if (problem) throw new Error(problem);
      return next === "docker" ? "Code runs in Docker from now on." : "Python runs in the browser from now on, with the button under the code.";
    });
  }

  function toggle(language) {
    const large = !language.on && !language.ready && language.megabytes > 1000;
    if (large && !window.confirm(`${language.label} takes about ${size(language.megabytes)}. Download it?`)) return;
    run("Saving…", () => send(`/languages/${language.id}`, { on: !language.on }).then(() => ""));
  }

  return (
    <section className="hub-section">
      <h2>Running code</h2>
      <p className="muted">
        In Docker, every run gets its own closed box that is thrown away afterwards. It has no network and cannot see your files, so
        nothing leaves this computer. Without Docker, only Python runs, inside your browser.
      </p>
      <Switch on={docker} disabled={busy} label={docker ? "Docker (recommended)" : "Docker is off (Python in the browser)"}
        onClick={() => choose(docker ? "browser" : "docker")} />
      {docker && (
        <>
          <p className="muted">
            {code.docker === "stopped" && !code.start_docker ? "Docker is closed." : DOCKER[code.docker]}{" "}
            {code.docker !== "missing" && !(code.docker === "running" && code.start_docker) && (
              <button type="button" className="secondary" disabled={busy} onClick={() => choose("docker")}>
                {code.docker === "stopped" ? "Open Docker now" : "Open it by itself from now on"}
              </button>
            )}
          </p>
          <h3>Languages</h3>
          <p className="muted">Only what you switch on is downloaded, once. This download is the only step that needs the internet.</p>
          {code.languages.map((one) => (
            <div className="tool-card" key={one.id}>
              <div className="tool-actions">
                <Switch on={one.on} disabled={busy || one.downloading} label={one.label} onClick={() => toggle(one)} />
                <span className="muted">
                  {one.downloading ? "Downloading…" : one.ready ? "Ready" : code.docker === "running" ? `Not downloaded, about ${size(one.megabytes)}` : ""}
                </span>
                {one.on && !one.ready && !one.downloading && code.docker === "running" && (
                  <button type="button" className="secondary" disabled={busy}
                    onClick={() => run("Saving…", () => send(`/languages/${one.id}`, { on: true }).then(() => ""))}
                    aria-label={`Download ${one.label}`}>Download</button>
                )}
              </div>
              {one.problem && <p className="notice error">{one.problem}</p>}
            </div>
          ))}
        </>
      )}
      {runs.length > 0 && (
        <details>
          <summary>The last runs in Docker ({runs.length})</summary>
          <ul>
            {runs.map((one) => <li key={one.at + one.language}>{new Date(one.at).toLocaleString()}: {one.language}, no network, no files</li>)}
          </ul>
          <p className="muted">All of them are in the audit log (Data &amp; backup).</p>
        </details>
      )}
    </section>
  );
}
