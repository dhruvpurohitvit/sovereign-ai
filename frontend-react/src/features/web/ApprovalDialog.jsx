import { useLayoutEffect, useRef } from "react";

// Shows the text exactly as the server holds it. The browser's own dialog keeps the keyboard inside and closes on Esc.
export default function ApprovalDialog({ proposal, sending, onSend, onReject }) {
  const dialogRef = useRef(null);
  useLayoutEffect(() => { // its cleanup still finds the dialog on the page
    const dialog = dialogRef.current;
    dialog.showModal();
    return () => dialog.close(); // gives the focus back to where it was
  }, []);

  const cancel = (event) => {
    event.preventDefault();
    if (!sending) onReject();
  };

  return (
    <dialog ref={dialogRef} className="web-dialog" aria-labelledby="web-dialog-title" aria-describedby="web-dialog-text"
      onCancel={cancel}>
      <h2 id="web-dialog-title">{proposal.kind === "search" ? "Send this search?" : "Open this page?"}</h2>
      <div id="web-dialog-text">
        <p>Exactly this text leaves your computer and goes to <strong>{proposal.host}</strong>:</p>
        <pre>{proposal.text}</pre>
        <p className="muted">
          Check it for names and private details. The automatic check does not notice something said in other words.
          Afterwards this chat cannot run code or create files.
        </p>
      </div>
      <div className="row-actions">
        {/* First, so it has the focus: pressing Enter by accident sends nothing. */}
        <button type="button" className="secondary" onClick={onReject} disabled={sending}>Do not send</button>
        <button type="button" className="primary" onClick={onSend} disabled={sending}>
          {sending ? "Sending…" : "Send"}
        </button>
      </div>
    </dialog>
  );
}
