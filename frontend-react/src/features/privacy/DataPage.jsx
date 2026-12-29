import { useCallback, useEffect, useState } from "react";
import { api, request } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";

const BASE = "/admin/store";
const send = (method, path, body) =>
  request(BASE + path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });

const KINDS = [
  ["chats", "Chats", "Days since a chat was last used. Its files and jobs go with it."],
  ["uploads", "Uploaded files", "Days since the file was sent."],
  ["generated", "Generated files", "Days since the file was made."],
  ["jobs", "Finished jobs", "Days since the job finished."],
];

const SECTION = { alignItems: "start", overflowWrap: "anywhere" }; // folder names are long
const BUTTON = { justifySelf: "start" };

const listed = (counts) => KINDS.map(([kind, label]) => `${label}: ${counts[kind]}`).join(" · ");
const size = (bytes) => (bytes < 1e6 ? `${Math.ceil(bytes / 1e3)} KB` : `${(bytes / 1e6).toFixed(1)} MB`);

export default function DataPage() {
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  // Runs one action at a time. The action returns the sentence to show.
  const run = useCallback(async (action) => {
    setBusy(true);
    setError("");
    setMessage("");
    try {
      setMessage((await action()) || "");
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }, []);

  return (
    <main className="page panel">
      <header className="page-header">
        <div>
          <p className="eyebrow">DATA</p>
          <h1>Keep, delete and back up.</h1>
          <p className="muted">Only you, the owner, can see this page.</p>
        </div>
      </header>
      <ErrorNotice error={error} />
      <div role="status">{busy ? <p className="notice">Working…</p> : message && <p className="notice">{message}</p>}</div>
      <Retention run={run} busy={busy} />
      <section className="settings-section" style={SECTION}>
        <div>
          <h2>Audit log</h2>
          <p className="muted">What was allowed and refused, as a text file. Its first line says whether the log is intact.</p>
        </div>
        <a className="secondary" style={BUTTON} href={`${api.baseUrl}${BASE}/audit`} download>Download the audit log</a>
      </section>
      <Backups run={run} busy={busy} />
    </main>
  );
}

function Retention({ run, busy }) {
  const [days, setDays] = useState(null);
  const [preview, setPreview] = useState(null);

  const show = useCallback((answer) => {
    setDays(Object.fromEntries(KINDS.map(([kind]) => [kind, answer.days[kind] ?? ""])));
    setPreview(answer.preview);
  }, []);

  useEffect(() => {
    run(async () => show(await request(`${BASE}/retention`)));
  }, [run, show]);

  if (!days) return null;

  function save(event) {
    event.preventDefault();
    run(async () => {
      const values = Object.fromEntries(KINDS.map(([kind]) => [kind, days[kind] === "" ? null : Number(days[kind])]));
      show(await send("PATCH", "/retention", values));
      return "Saved. Nothing has been deleted.";
    });
  }

  function purge() {
    if (!window.confirm(`Delete for good? ${listed(preview)}`)) return;
    run(async () => {
      const result = await send("POST", "/retention/purge");
      show(await request(`${BASE}/retention`));
      const failed = result.failed ? ` ${result.failed} chats could not be cleaned up completely. Try again later.` : "";
      return `Deleted. ${listed(result.deleted)}.${failed}`;
    });
  }

  const nothing = !Object.values(preview).some(Boolean);
  return (
    <form className="settings-section" style={SECTION} onSubmit={save}>
      <div>
        <h2>How long to keep things</h2>
        <p className="muted">Empty means for ever. Deleted text can stay on the disk until something else overwrites it.</p>
      </div>
      {KINDS.map(([kind, label, help]) => (
        <label key={kind}>
          {label}
          <input type="number" min="1" max="36500" placeholder="For ever" value={days[kind]}
            onChange={(event) => setDays({ ...days, [kind]: event.target.value })} />
          <small>{help}</small>
        </label>
      ))}
      <button className="secondary" style={BUTTON} type="submit" disabled={busy}>Save</button>
      <div>
        <p className="muted">Older than the saved days: {listed(preview)}</p>
        <button className="secondary" type="button" onClick={purge} disabled={busy || nothing}>Delete these now</button>
      </div>
    </form>
  );
}

function Backups({ run, busy }) {
  const [data, setData] = useState(null);
  const [passphrase, setPassphrase] = useState("");
  const [again, setAgain] = useState("");
  const [chosen, setChosen] = useState("");
  const [oldPassphrase, setOldPassphrase] = useState("");
  const [unpacked, setUnpacked] = useState(null);

  useEffect(() => {
    request(`${BASE}/backups`).then(setData).catch(() => {}); // the retention part shows the same error
  }, []);

  function create(event) {
    event.preventDefault();
    run(async () => {
      if (passphrase !== again) throw new Error("The two passphrases differ.");
      const made = await send("POST", "/backups", { passphrase });
      setPassphrase("");
      setAgain("");
      setData(await request(`${BASE}/backups`));
      return `Made ${made.name} (${size(made.bytes)}). Keep a copy on another disk.`;
    });
  }

  function unpack(event) {
    event.preventDefault();
    setUnpacked(null);
    run(async () => {
      setUnpacked(await send("POST", `/backups/${encodeURIComponent(chosen)}/unpack`, { passphrase: oldPassphrase }));
      setOldPassphrase("");
      return "The backup is sound. Nothing has been replaced yet.";
    });
  }

  return (
    <>
      <form className="settings-section" style={SECTION} onSubmit={create}>
        <div>
          <h2>Make a backup</h2>
          <p className="muted">
            One encrypted file with all accounts, chats, files, the document index and the audit log. Nobody can open it
            without the passphrase, and nobody can recover a lost passphrase.
          </p>
        </div>
        <label>Passphrase, at least 12 characters
          <input type="password" autoComplete="new-password" minLength="12" required value={passphrase}
            onChange={(event) => setPassphrase(event.target.value)} />
        </label>
        <label>The same again
          <input type="password" autoComplete="new-password" minLength="12" required value={again}
            onChange={(event) => setAgain(event.target.value)} />
        </label>
        <button className="secondary" style={BUTTON} type="submit" disabled={busy}>Make a backup</button>
        {data && (
          <div>
            {data.backups.map((file) => (
              <p key={file.name}>
                <a className="secondary" href={`${api.baseUrl}${BASE}/backups/${encodeURIComponent(file.name)}`} download>{file.name}</a>
                {" "}<small className="muted">{size(file.bytes)}</small>
              </p>
            ))}
          </div>
        )}
      </form>
      <form className="settings-section" style={SECTION} onSubmit={unpack}>
        <div>
          <h2>Restore a backup</h2>
          <p className="muted">
            This checks and unpacks the backup beside your data. You then stop Sovereign and run one command, so nothing
            is replaced while people are using it. A backup from elsewhere goes into {data ? data.folder : "the backups folder"} first.
          </p>
        </div>
        <label>Backup
          <select required value={chosen} onChange={(event) => setChosen(event.target.value)}>
            <option value="">Choose</option>
            {data?.backups.map((file) => <option key={file.name} value={file.name}>{file.name}</option>)}
          </select>
        </label>
        <label>Its passphrase
          <input type="password" autoComplete="off" required value={oldPassphrase}
            onChange={(event) => setOldPassphrase(event.target.value)} />
        </label>
        <button className="secondary" style={BUTTON} type="submit" disabled={busy}>Check and unpack</button>
        {unpacked && (
          <div role="status">
            <p>To use it, stop Sovereign and run this in {unpacked.run_in}:</p>
            <p><code>{unpacked.command}</code></p>
            <p className="muted">
              Your present data is moved aside, not deleted. If you change your mind, delete {unpacked.folder}: it holds
              readable copies.
            </p>
          </div>
        )}
      </form>
    </>
  );
}
