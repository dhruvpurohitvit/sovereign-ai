import { useEffect, useRef } from "react";
import ToolSteps from "../agents/ToolSteps";
import CodeBlock from "../sandbox/CodeBlock";
import { looksLikePython, splitAnswer } from "../sandbox/codeBlocks";

function Message({ message, sessionId }) {
  const { generatedCode, toolResult } = message;
  return (
    <article className={`message ${message.role}`}>
      <div className="message-role">{message.role === "user" ? "You" : "Sovereign AI"}</div>
      <div className="message-content">
        {message.role !== "assistant" ? message.content : splitAnswer(message.content || "").map((part, index) => (
          // The code is part of the key, so that output never stays under another block.
          part.type === "code"
            ? <CodeBlock key={`${index}-${part.text}`} code={part.text} python={part.python} sessionId={sessionId} />
            : <div key={index}>{part.text}</div>
        ))}
      </div>
      <ToolSteps steps={message.toolSteps} sessionId={sessionId} />
      {message.attachment && <small className="file-pill">📎 {message.attachment}</small>}
      {message.selectedModel && <small className="model-chip">{message.selectedModel}</small>}
      {generatedCode && generatedCode.trim() !== (message.content || "").trim() && (
        <details>
          <summary>Generated code</summary>
          <CodeBlock key={generatedCode} code={generatedCode} python={looksLikePython(generatedCode)} sessionId={sessionId} />
        </details>
      )}
      {toolResult && toolResult.execution_required !== false && (
        <details>
          <summary>Tool execution</summary>
          <pre>{JSON.stringify(toolResult, null, 2)}</pre>
        </details>
      )}
    </article>
  );
}

// The answer being made: queue position, then steps, then the text as it is written.
function PendingAnswer({ job }) {
  let body;
  if (job?.status === "queued") {
    body = (
      <div className="loader">
        {job.stage || "Waiting for the GPU"}
        {job.position > 1 ? ` (${job.position - 1} ahead of you)` : ""}…
      </div>
    );
  } else if (job?.text) {
    body = <div className="message-content streaming">{job.text}<span className="caret" /></div>;
  } else {
    body = (
      <ol className="job-stages">
        {(job?.stages || []).map((stage) => (
          <li key={stage.index} className={stage.type}>{stage.message}</li>
        ))}
        <li className="loader">Working on your laptop's GPU…</li>
      </ol>
    );
  }
  return (
    <div className="message assistant pending">
      <div className="message-role">Sovereign AI</div>
      {body}
      {!job?.text && (
        <small className="muted">You can close this page; the answer will be here when you come back.</small>
      )}
    </div>
  );
}

export default function MessageList({ messages, busy, activeJob, sessionId }) {
  const endRef = useRef(null);

  useEffect(() => {
    // Follow the answer as it is written (instant while streaming, smooth otherwise).
    endRef.current?.scrollIntoView({ behavior: activeJob?.text ? "auto" : "smooth", block: "end" });
  }, [messages, activeJob]);

  return (
    <div className="message-list">
      {!messages.length && (
        <div className="empty-state">
          <div className="empty-icon">✦</div>
          <h2>Start a local session</h2>
          <p>Ask a question, upload a document, or request a Word, PowerPoint, or CSV artifact.</p>
        </div>
      )}
      {messages.map((message, index) => (
        <Message key={`${message.role}-${index}`} message={message} sessionId={sessionId} />
      ))}
      {busy && <PendingAnswer job={activeJob} />}
      <div ref={endRef} />
    </div>
  );
}
