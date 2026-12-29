import { useState } from "react";
import SentryBadge from "../status/SentryBadge";
import ChatList from "./ChatList";

export default function ChatSidebar({ sessionId, busy, onNewSession, onOpenSession, models, settings, setSettings }) {
  const [showControls, setShowControls] = useState(false);
  const update = (key) => (e) => setSettings({ ...settings, [key]: e.target.value });

  return (
    <aside className="sidebar panel">
      <div className="brand">
        <span className="brand-mark">S</span>
        <div>
          <strong>Sovereign AI</strong>
          <small>Local workbench</small>
        </div>
      </div>
      <button className="primary full" onClick={onNewSession}>
        + New session
      </button>
      <div className="session-label">
        Current session <code>{sessionId || "Not started"}</code>
      </div>
      <ChatList sessionId={sessionId} busy={busy} onOpen={onOpenSession} />
      <button className="secondary full mobile-only" onClick={() => setShowControls(!showControls)}>
        {showControls ? "Hide model settings" : "Model settings"}
      </button>
      <section className={`control-group ${showControls ? "" : "collapsible"}`}>
        <h3>Model routing</h3>
        <select value={settings.modelId} onChange={update("modelId")}>
          <option value="auto">Auto-detect</option>
          {models.map((model) => (
            <option key={model.id} value={model.id}>
              {model.id}
            </option>
          ))}
        </select>
        <label>
          Temperature <output>{settings.temperature}</output>
          <input
            type="range"
            min="0"
            max="2"
            step="0.1"
            value={settings.temperature}
            onChange={update("temperature")}
          />
        </label>
        <label>
          Context window <output>{settings.numCtx}</output>
          <input
            type="range"
            min="2048"
            max="32768"
            step="1024"
            value={settings.numCtx}
            onChange={update("numCtx")}
          />
        </label>
        <label>
          System prompt
          <textarea value={settings.systemPrompt} onChange={update("systemPrompt")} placeholder="Optional instruction" />
        </label>
      </section>
      <section className={`control-group sentry-mini ${showControls ? "" : "collapsible"}`}>
        <h3>Network sentry</h3>
        <SentryBadge />
      </section>
    </aside>
  );
}
