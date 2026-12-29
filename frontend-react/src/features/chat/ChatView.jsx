import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { AccessBar } from "../../Sharing";
import ErrorNotice from "../../components/ErrorNotice";
import PrivacyBadge from "../status/PrivacyBadge";
import { shownMessages } from "../agents/history";
import WebPanel from "../web/WebPanel";
import ArtifactList from "./ArtifactList";
import ChatSidebar from "./ChatSidebar";
import Composer from "./Composer";
import MessageList from "./MessageList";
import { useJobFollow } from "./useJobFollow";
import { useVoice } from "../voice/useVoice";

const sessionKey = "sovereign-session";

function answerFrom(result) {
  return {
    role: "assistant",
    content: result.final_output || "Task completed successfully.",
    selectedModel: result.selected_model,
    generatedCode: result.generated_code,
    toolResult: result.tool_result,
    toolSteps: result.tool_steps,
  };
}

export default function ChatView({ settings, setSettings, access, refreshAccess }) {
  const [sessionId, setSessionId] = useState(() => localStorage.getItem(sessionKey) || "");
  const [messages, setMessages] = useState([]);
  const [artifacts, setArtifacts] = useState([]);
  const [file, setFile] = useState(null);
  const [models, setModels] = useState([]);
  const [prompt, setPrompt] = useState("");
  const [agent, setAgent] = useState(""); // tools for the next message only
  const [error, setError] = useState("");
  // Set when the server assigns a session to a message we just sent, so the
  // reload below does not wipe the message that is already on screen.
  const ownSessionRef = useRef(null);
  const { busy, setBusy, activeJob, followJob, cancelJob } = useJobFollow({
    onFinished: showOutcome,
    onError: setError,
  });

  const voice = useVoice({
    busy,
    onError: setError,
    // Once an app was read, its chat may not control apps any more. So each spoken order to an app gets a chat of its own.
    onSaid: (text, app) => send(text, app || agent, Boolean(app)),
  });

  function rememberSession(id) {
    setSessionId(id);
    localStorage.setItem(sessionKey, id);
  }

  function adoptSession(id) {
    ownSessionRef.current = id;
    rememberSession(id);
  }

  function showOutcome(job) {
    // The user has started another chat meanwhile. The answer is stored in its own.
    if (ownSessionRef.current && ownSessionRef.current !== job.session_id) return;
    if (job.status === "done" && job.result) {
      const result = job.result;
      adoptSession(result.session_id || job.session_id);
      setMessages((current) => [...current, answerFrom(result)]);
      setArtifacts(result.artifacts || []);
      voice.read(result.final_output);
    } else if (job.status === "error") {
      setError(job.error || "The request failed.");
    }
  }

  async function loadSession(id) {
    if (!id) return;
    try {
      const [history, artifactData] = await Promise.all([api.history(id), api.artifacts(id)]);
      if (ownSessionRef.current && ownSessionRef.current !== id) return; // another chat was opened meanwhile
      setMessages(shownMessages(history.history || []));
      setArtifacts(artifactData.artifacts || []);
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  useEffect(() => {
    api.models().then(setModels).catch((e) => setError(e.message));
    if (sessionId && ownSessionRef.current === sessionId) return;
    // Session hydration is an external API synchronization triggered by the session key.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (sessionId) loadSession(sessionId);
  }, [sessionId]);

  async function newSession() {
    try {
      const result = await api.newSession();
      adoptSession(result.session_id);
      setMessages([]);
      setArtifacts([]);
      setFile(null);
      setError("");
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  function openSession(id) {
    if (busy || id === sessionId) return;
    adoptSession(id);
    setMessages([]);
    setArtifacts([]);
    setFile(null);
    setError("");
    loadSession(id);
  }

  function sendMessage(event) {
    event.preventDefault();
    send(prompt.trim(), agent);
  }

  async function send(userPrompt, tools, newChat = false) {
    if ((!userPrompt && !file) || busy) return;
    setMessages((current) => [
      ...(newChat ? [] : current),
      { role: "user", content: userPrompt || "(sent a file)", attachment: file?.name },
    ]);
    setPrompt("");
    setError("");
    setBusy(true);
    try {
      const job = await api.submitJob({ ...settings, prompt: userPrompt, sessionId: newChat ? "" : sessionId, file, agent: tools });
      refreshAccess?.();
      setFile(null);
      setAgent("");
      adoptSession(job.session_id);
      followJob(job.job_id);
    } catch (requestError) {
      setBusy(false);
      setError(requestError.message);
      refreshAccess?.();
    }
  }

  return (
    <div className="workspace-grid">
      <ChatSidebar
        sessionId={sessionId}
        busy={busy}
        onNewSession={newSession}
        onOpenSession={openSession}
        models={models}
        settings={settings}
        setSettings={setSettings}
      />

      <main className="chat panel">
        <header className="page-header">
          <div>
            <p className="eyebrow">PRIVATE COMPUTE / CHAT</p>
            <h1>Ask your local intelligence.</h1>
            <p className="muted">
              Documents, code, and generated work stay inside your workbench.
            </p>
          </div>
          <PrivacyBadge />
        </header>
        <div className="mobile-only privacy-strip"><PrivacyBadge /></div>
        <AccessBar access={access} />
        <ErrorNotice error={error} />
        <MessageList messages={messages} busy={busy} activeJob={activeJob} sessionId={sessionId} />
        <WebPanel sessionId={sessionId} onSession={adoptSession} refresh={busy} />
        <Composer
          prompt={prompt}
          setPrompt={setPrompt}
          file={file}
          setFile={setFile}
          settings={settings}
          setSettings={setSettings}
          access={access}
          busy={busy}
          canCancel={activeJob?.status === "queued" || !!activeJob?.agent}
          agent={agent}
          setAgent={setAgent}
          voice={voice}
          onSend={sendMessage}
          onCancel={cancelJob}
        />
        <ArtifactList artifacts={artifacts} sessionId={sessionId} />
      </main>
    </div>
  );
}
