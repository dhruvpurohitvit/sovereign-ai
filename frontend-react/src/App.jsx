import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { ConsentGate, HostPage, JoinPage } from "./Sharing";
import LoginPage from "./features/auth/LoginPage";
import SignupPage from "./features/auth/SignupPage";
import WelcomePage from "./features/auth/WelcomePage";
import ChatView from "./features/chat/ChatView";
import DevicesPage from "./features/devices/DevicesPage";
import DataPage from "./features/privacy/DataPage";
import ModelHub from "./features/models/ModelHub";
import Projects from "./features/projects/Projects";
import SettingsPage from "./features/settings/SettingsPage";
import Status from "./features/status/Status";
import WebIndicator from "./features/web/WebIndicator";
import ProofPage from "./features/proof/ProofPage";
import StopBar from "./features/tools/StopBar";
import ToolsPage from "./features/tools/ToolsPage";
import SetupPage from "./features/setup/SetupPage";
import ModeButton from "./features/setup/ModeButton";

const initialChatSettings = { modelId: "auto", temperature: 0, numCtx: 8192, systemPrompt: "" };

// The account's saved preferences, as the chat screen names them.
const chatSettingsFrom = (saved) => ({
  modelId: saved.default_model,
  temperature: saved.default_temperature,
  numCtx: saved.default_num_ctx,
  systemPrompt: saved.default_system_prompt,
});

const navItemsFor = (role) => [
  ["chat", "Workbench"],
  ...(role === "owner" ? [["models", "Model hub"]] : []),
  ["projects", "Projects"],
  ["devices", "Phone & devices"],
  ...(role === "owner" ? [["setup", "Set-up"], ["host", "Host"], ["tools", "Tools"], ["data", "Data & backup"], ["proof", "Proof"]] : []),
  ...(role === "guest" ? [] : [["status", "System status"]]),
  ["settings", "Settings"],
];

// A chat session id belongs to one account; drop it whenever the account may change.
const forgetChatSession = () => localStorage.removeItem("sovereign-session");

export default function App() {
  const [page, setPage] = useState("chat");
  const [settings, setSettings] = useState(initialChatSettings);
  const [user, setUser] = useState(null);
  const [authLoading, setAuthLoading] = useState(true);
  // "welcome" | "login" | "signup" | "join" | "app"
  const [authScreen, setAuthScreen] = useState("welcome");
  const [authStatus, setAuthStatus] = useState({ needs_setup: false, signup_open: false });
  const [pairError, setPairError] = useState("");
  const [joinCode, setJoinCode] = useState("");
  const [access, setAccess] = useState(null);
  const [mode, setMode] = useState("");
  const refreshAccess = () => api.access().then(setAccess).catch(() => {});

  const enterApp = useCallback((nextUser) => {
    forgetChatSession();
    setUser(nextUser);
    setAuthScreen("app");
  }, []);

  const leaveApp = useCallback((screen) => {
    forgetChatSession();
    setAccess(null); // the next person must not see this one's menus
    setUser(null);
    setAuthScreen(screen);
  }, []);

  // On mount: follow an invite link (/#join=CODE) or a pairing link (/#pair=CODE) if there is one,
  // otherwise check whether there is already a valid server session cookie.
  useEffect(() => {
    const hashParams = new URLSearchParams(window.location.hash.slice(1));
    // Take a one-time code out of the address bar and history right away.
    const dropHash = () => window.history.replaceState(null, "", window.location.pathname);

    const inviteCode = hashParams.get("join");
    if (inviteCode) {
      dropHash();
      // The address is read once, when the page opens.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setJoinCode(inviteCode);
      setAuthScreen("join");
      setAuthLoading(false);
      return undefined;
    }

    const pairCode = hashParams.get("pair");
    if (pairCode) {
      dropHash();
      api
        .pairRedeem(pairCode)
        .then((result) => enterApp(result.user))
        .catch((e) => {
          setPairError(e.message);
          setAuthScreen("login");
        })
        .finally(() => setAuthLoading(false));
      return undefined;
    }

    api.authStatus().then((status) => {
      setAuthStatus(status);
      if (status.needs_setup) setAuthScreen("signup");
    }).catch(() => {});
    api
      .authMe()
      .then((result) => {
        if (result.user) {
          // Same account as before, so its chat session is kept.
          setUser(result.user);
          setAuthScreen("app");
        } else {
          setAuthScreen((current) => (current === "signup" ? current : "welcome"));
        }
      })
      .catch(() => {
        setAuthScreen("welcome");
      })
      .finally(() => setAuthLoading(false));
    return undefined;
  }, [enterApp]);

  // If ANY protected endpoint returns 401 while the user is mid-session
  // (genuine cookie expiry), send them to the login page, NOT the welcome page.
  useEffect(() => {
    const handleExpired = () => leaveApp("login");
    window.addEventListener("sovereign-auth-expired", handleExpired);
    return () => window.removeEventListener("sovereign-auth-expired", handleExpired);
  }, [leaveApp]);

  useEffect(() => {
    if (!user) return undefined;
    refreshAccess();
    // Limits, pauses and privacy changes made by the host show up within a minute.
    const timer = setInterval(refreshAccess, 60000);
    return () => clearInterval(timer);
  }, [user]);

  useEffect(() => {
    if (!user) return;
    api.userSettings().then((saved) => {
      setSettings(chatSettingsFrom(saved));
      // The tray icon opens a specific page with ?page=host.
      const requested = new URLSearchParams(window.location.search).get("page");
      if (requested) window.history.replaceState(null, "", window.location.pathname + window.location.hash);
      setPage(requested || saved.default_landing_page || "chat");
      document.documentElement.dataset.theme = saved.theme || "dark";
    }).catch(() => {});
  }, [user]);

  if (authLoading) {
    return (
      <main className="login-shell">
        <div className="loader">Checking secure session…</div>
      </main>
    );
  }

  const showWelcome = () => setAuthScreen("welcome");

  if (authScreen === "welcome") {
    return (
      <WelcomePage
        onContinue={() => setAuthScreen("login")}
        onSignup={authStatus.signup_open ? () => setAuthScreen("signup") : null}
        onJoin={() => setAuthScreen("join")}
      />
    );
  }
  if (authScreen === "login") {
    return <LoginPage notice={pairError} onLogin={enterApp} onBack={showWelcome} />;
  }
  if (authScreen === "join") {
    return <JoinPage initialCode={joinCode} onJoined={enterApp} onBack={showWelcome} />;
  }
  if (authScreen === "signup") {
    return <SignupPage firstRun={authStatus.needs_setup} onSignup={enterApp} onBack={showWelcome} />;
  }

  async function logout() {
    try {
      await api.logout();
    } catch {
      // ignore: clear client state regardless
    }
    leaveApp("welcome");
  }

  if (access?.needs_consent) {
    return (
      <ConsentGate
        access={access}
        onAccepted={setAccess}
        onLeave={() => {
          leaveApp("welcome");
          setAccess(null);
        }}
      />
    );
  }

  const role = access?.role || user.role;

  return (
    <div className="app-shell">
      {role === "owner" && <StopBar />}
      <nav className="topbar">
        <div className="brand">
          <span className="brand-mark">S</span>
          <div>
            <strong>Sovereign AI</strong>
            <small>Private workbench</small>
          </div>
        </div>
        <div className="nav-links">
          {navItemsFor(role).map(([id, label]) => (
            <button className={page === id ? "active" : ""} key={id} onClick={() => setPage(id)}>
              {label}
            </button>
          ))}
        </div>
        <div className="user-menu">
          {role === "owner" && <ModeButton mode={mode} setMode={setMode} />}
          <span>{user.name || user.username}</span>
          <button onClick={logout}>Sign out</button>
        </div>
      </nav>
      <WebIndicator />

      {page === "chat" && (
        <ChatView key={`chat-${mode === "personal"}`} settings={settings} setSettings={setSettings} access={access} refreshAccess={refreshAccess} />
      )}
      {page === "models" && role !== "guest" && <ModelHub />}
      {page === "host" && role === "owner" && <HostPage />}
      {page === "setup" && role === "owner" && <SetupPage key={mode} />}
      {page === "tools" && role === "owner" && <ToolsPage key={mode} />}
      {page === "data" && role === "owner" && <DataPage />}
      {page === "proof" && role === "owner" && <ProofPage />}
      {page === "projects" && <Projects />}
      {page === "status" && role !== "guest" && <Status />}
      {page === "devices" && <DevicesPage />}
      {page === "settings" && (
        <SettingsPage onSettingsSaved={(saved) => setSettings(chatSettingsFrom(saved))} />
      )}

      <footer>All processing is routed through your configured local backend.</footer>
    </div>
  );
}
