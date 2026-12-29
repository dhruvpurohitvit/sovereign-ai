const TEXT = {
  listening: "Listening. Say what you want.",
  understanding: "Understanding…",
  answering: "Working on it…",
  reading: "Reading the answer.",
};

/** The switch in the message box, and what voice is doing right now. */
export default function VoiceSwitch({ voice }) {
  if (!voice.offered) return null;
  return (
    <>
      <button type="button" role="switch" aria-checked={voice.on} className={`think-toggle voice-switch ${voice.on ? "on" : ""}`}
        onClick={voice.toggle} title="Speak instead of typing. Your voice stays on the host's computer.">
        <span className="voice-dot" aria-hidden="true" />
        {voice.on ? "Voice is on" : "Voice"}
      </button>
      {voice.on && <small role="status" className="muted">{TEXT[voice.state]}</small>}
      {voice.on && voice.state === "reading" && (
        <button type="button" className="text-button" onClick={voice.quiet}>Stop reading</button>
      )}
    </>
  );
}
