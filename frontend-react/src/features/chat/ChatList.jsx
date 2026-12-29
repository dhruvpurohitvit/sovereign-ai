import { useEffect, useState } from "react";
import { api } from "../../api";

/** The user's earlier chats, last used first. Read again when a chat starts or an answer is finished. */
export default function ChatList({ sessionId, busy, onOpen }) {
  const [chats, setChats] = useState([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let current = true;
    api
      .sessions()
      .then((result) => {
        if (!current) return;
        setChats((result.sessions || []).filter((chat) => chat.first_message));
        setError("");
      })
      .catch((e) => current && setError(e.message));
    return () => {
      current = false;
    };
  }, [sessionId, busy]);

  return (
    <nav className="chat-list" aria-label="Your chats">
      <h3>Your chats</h3>
      {error && <small role="alert">{error}</small>}
      {!error && !chats.length && <small>None yet. They appear here after your first message.</small>}
      {chats.map((chat) => (
        <button
          key={chat.session_id}
          disabled={busy}
          aria-current={chat.session_id === sessionId ? "true" : undefined}
          title={chat.first_message.slice(0, 300)}
          onClick={() => onOpen(chat.session_id)}
        >
          <span>{chat.first_message.slice(0, 120)}</span>
          <small>{new Date(chat.last_activity || chat.created_at).toLocaleDateString()}</small>
        </button>
      ))}
    </nav>
  );
}
