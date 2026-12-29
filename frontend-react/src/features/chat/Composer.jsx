import ToolsPicker from "../agents/ToolsPicker";
import VoiceSwitch from "../voice/VoiceSwitch";

// The message box with its attachment, "think deeply" and cancel controls.
export default function Composer(props) {
  const { prompt, setPrompt, file, setFile, settings, setSettings, access, busy, canCancel, onSend, onCancel } = props;
  const pickFile = (e) => setFile(e.target.files?.[0] || null);

  function sendOnEnter(e) {
    // On phones Enter adds a line; the send button sends.
    const touch = window.matchMedia("(pointer: coarse)").matches;
    if (e.key === "Enter" && !e.shiftKey && !touch) {
      e.preventDefault();
      onSend(e);
    }
  }

  let attachment;
  if (file) {
    attachment = (
      <span className="file-pill">
        {file.name}
        <button type="button" onClick={() => setFile(null)} aria-label="Remove file">
          ×
        </button>
      </span>
    );
  } else if (access && !access.allow_files) {
    attachment = <small className="muted">The host has not enabled uploads for you.</small>;
  } else {
    attachment = (
      <>
        <label className="attach-button">
          📷 Camera
          <input type="file" accept="image/*" capture="environment" onChange={pickFile} />
        </label>
        <label className="attach-button">
          📎 File
          <input
            type="file"
            accept=".txt,.md,.pdf,.png,.jpg,.jpeg,.webp,.heic,.csv,.json,.docx,.pptx,.xlsx,.py,.js,.java,.sql"
            onChange={pickFile}
          />
        </label>
      </>
    );
  }

  return (
    <form className="composer" onSubmit={onSend}>
      <div className="attachment-row">
        {attachment}
        <label
          className={`think-toggle ${settings.think ? "on" : ""}`}
          title="Reason step by step before answering: better for maths, logic and tricky code, but slower"
        >
          <input
            type="checkbox"
            checked={!!settings.think}
            onChange={(e) => setSettings({ ...settings, think: e.target.checked })}
          />
          🧠 Think deeply
        </label>
        <VoiceSwitch voice={props.voice} />
        <ToolsPicker value={props.agent} onChange={props.setAgent} />
        {canCancel && (
          <button type="button" className="text-button" onClick={onCancel}>
            Cancel request
          </button>
        )}
      </div>
      <div className="compose-line">
        <textarea
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder={file ? "Add a question about this file (optional)" : "Ask Sovereign AI anything..."}
          rows="2"
          enterKeyHint="send"
          onKeyDown={sendOnEnter}
        />
        <button
          className="send-button"
          disabled={busy || (!prompt.trim() && !file) || (access && !access.can_send)}
          aria-label="Send message"
        >
          ↑
        </button>
      </div>
    </form>
  );
}
