import { useEffect, useRef, useState } from "react";
import { request } from "../../api";
import ErrorNotice from "../../components/ErrorNotice";

const PATH = "/admin/setup/mode";

/** The owner's small button at the top: Confidential or Personal, until Sovereign is closed. */
export default function ModeButton({ mode, setMode }) {
  const dialog = useRef(null);
  const [here, setHere] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    const read = () => request(PATH).then((now) => { setMode(now.mode); setHere(now.here); }).catch(() => {});
    read();
    // Another window may have changed it, or Sovereign was started again.
    window.addEventListener("focus", read);
    return () => window.removeEventListener("focus", read);
  }, [setMode]);

  async function choose(wanted) {
    setBusy(true);
    setError("");
    try {
      const body = JSON.stringify({ mode: wanted });
      setMode((await request(PATH, { method: "POST", headers: { "Content-Type": "application/json" }, body })).mode);
      dialog.current.close();
    } catch (e) {
      setError(e.message);
      if (!dialog.current.open) dialog.current.showModal();
    }
    setBusy(false);
  }

  if (!mode) return null;
  const personal = mode === "personal";
  const press = () => {
    if (personal) return choose("confidential");
    setError("");
    return dialog.current.showModal();
  };
  return (
    <>
      <button type="button" className={`mode-button ${personal ? "personal" : ""}`} onClick={press} disabled={busy}
        title={personal ? "Voice, apps and tool servers can be used. Click to lock them." : "Voice, apps and tool servers are locked. Click to change."}>
        <span className="voice-dot" aria-hidden="true" />{personal ? "Personal" : "Confidential"}
      </button>
      <dialog ref={dialog} className="web-dialog mode-dialog" aria-labelledby="mode-title">
        <h2 id="mode-title">{personal ? "Back to Confidential mode" : "Use Personal mode?"}</h2>
        {!personal && (
          <>
            <p>It unlocks voice, control of apps and tool servers. Each of them still has its own switch, and risky steps still ask you.</p>
            <p className="muted">It lasts until Sovereign is closed. Then it is Confidential again.</p>
            {!here && <p>This works only on the computer Sovereign runs on.</p>}
          </>
        )}
        <ErrorNotice error={error} />
        <div className="row-actions">
          <button type="button" className="secondary" onClick={() => dialog.current.close()}>Stay in {personal ? "Personal" : "Confidential"}</button>
          <button type="button" className="primary" onClick={() => choose(personal ? "confidential" : "personal")} disabled={busy || (!personal && !here)}>
            Use {personal ? "Confidential" : "Personal"} mode
          </button>
        </div>
      </dialog>
    </>
  );
}
