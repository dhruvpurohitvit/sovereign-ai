// Runs Python only while the server says this user is not blocked, and reports every breach to it.
// When the server cannot be told, the breach is remembered in this browser and Python stays blocked.
import { api } from "../../api";
import { approveAgain, BREACHES, runPython } from "../../sandbox";

const unreportedKey = (user) => `sovereign-sandbox-unreported:${user}`;

/** What the server knows, after telling it about a breach it could not be told about earlier. */
async function currentState(sessionId) {
  const state = await api.sandboxState(sessionId);
  const unreported = localStorage.getItem(unreportedKey(state.user));
  return unreported ? { ...state, ...await report(state.user, unreported) } : state;
}

async function report(user, reason) {
  localStorage.setItem(unreportedKey(user), reason);
  const state = await api.reportSandboxBreach(reason);
  localStorage.removeItem(unreportedKey(user));
  return state;
}

/** Like runPython, and also {blocked}: Python may not run again until allowAgain(). Call it only from a click. */
export async function runGuarded(code, onOutput, sessionId) {
  let state;
  try {
    state = await currentState(sessionId);
  } catch (error) {
    const stderr = `Python did not run, because the server could not be asked first: ${error.message}`;
    return { ok: false, stdout: "", stderr, reason: "unavailable", blocked: false };
  }
  if (state.refused) return { ok: false, stdout: "", stderr: state.refused, reason: "refused", blocked: false };
  if (state.blocked) return { ok: false, stdout: "", stderr: "", reason: state.blocked, blocked: true };
  const result = await runPython(code, { onOutput });
  if (BREACHES.has(result.reason)) await report(state.user, result.reason).catch(() => {}); // told before the next run
  return { ...result, blocked: BREACHES.has(result.reason) || result.reason === "blocked" };
}

/** The user's own "Allow again". Throws when the server does not agree; Python then stays blocked. */
export async function allowAgain() {
  await currentState();
  await api.allowSandbox();
  approveAgain();
}
