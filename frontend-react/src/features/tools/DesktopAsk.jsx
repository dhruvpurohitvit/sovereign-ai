import { useLayoutEffect, useRef, useState } from "react";

// One action in another app, exactly as the server holds it. The stop button is repeated here, because the page behind
// an open dialog cannot be clicked.
export default function DesktopAsk({ ask, onDecide, onStop }) {
  const dialogRef = useRef(null);
  const [sent, setSent] = useState(false);
  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    dialog.showModal();
    return () => dialog.close();
  }, []);
  const once = (action) => () => {
    setSent(true);
    action();
  };

  return (
    <dialog ref={dialogRef} className="web-dialog" aria-labelledby="desktop-ask-title" aria-describedby="desktop-ask-text"
      onCancel={(event) => { event.preventDefault(); if (!sent) once(() => onDecide(false))(); }}>
      <h2 id="desktop-ask-title">{ask.action === "type" ? "Let the AI type this?" : "Let the AI press this?"}</h2>
      <div id="desktop-ask-text">
        <p>In the window “{ask.window}” of <strong>{ask.program}</strong>:</p>
        <pre>{ask.control}</pre>
        {ask.action === "type" && <><p>This text goes in:</p><pre>{ask.text || "(nothing: it is emptied)"}</pre></>}
        {ask.replaces && <><p>It replaces what stands there now:</p><pre>{ask.replaces}</pre></>}
        <p className="muted">The app chooses the names of its buttons. If you are not sure what this does, do not allow it.</p>
      </div>
      <div className="row-actions">
        {/* First, so it has the focus: pressing Enter by accident allows nothing. */}
        <button type="button" className="secondary" onClick={once(() => onDecide(false))} disabled={sent}>Do not allow</button>
        <button type="button" className="primary" onClick={once(() => onDecide(true))} disabled={sent}>Allow once</button>
        <button type="button" className="stop-button" onClick={onStop}>Stop all tools now</button>
      </div>
    </dialog>
  );
}
