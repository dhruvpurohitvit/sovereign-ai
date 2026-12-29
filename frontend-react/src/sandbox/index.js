// Runs Python in the user's browser, never on the server.
//
// Each run gets a new hidden frame (public/sandbox.html) with an opaque origin and a policy that allows no
// connection. The frame starts one worker for the run. This page downloads Pyodide, because the frame cannot.
// Everything that comes back is untrusted text: show it as text, never as HTML.
import { FILES, PACKAGES } from "./manifest.js";

const MIB = 1024 * 1024;
const LOAD_MS = 60_000;
const MAX_TIMEOUT_MS = 120_000;
const MAX_CODE = MIB; // characters
export const MAX_FILES = 25 * MIB; // all files together
export const FILE_NAME = /^[^/\\\0]{1,200}$/;
const MAX_OUTPUT = 256 * 1024; // characters, stdout and stderr together
const MAX_MEMORY = 512 * MIB; // Python's WebAssembly memory
const MAX_DETAIL = 300;

// These stop the run and block later ones until the user approves again.
export const BREACHES = new Set(["timeout", "memory", "output", "violation", "malformed"]);

let running = false;
let tripped = "";

/** The user looked at the breach and allows Python to run again. Call this only from a click. */
export function approveAgain() {
  tripped = "";
}

/**
 * Run Python and always resolve to {ok, stdout, stderr, reason}.
 * files: {name: string | Uint8Array}, placed in Python's working folder. onOutput: ({stream, text}) while running.
 * reason: "" when ok; "error" (Python raised); "timeout", "memory", "output", "violation", "malformed" (breaches);
 * "blocked" (after a breach, until approveAgain); "busy"; "input" (code or files refused); "unavailable".
 * An explanation for people is added to stderr.
 */
export async function runPython(code, { files = {}, timeoutMs = 10_000, onOutput } = {}) {
  const refuse = (reason, stderr) => ({ ok: false, stdout: "", stderr, reason });
  if (tripped) return refuse("blocked", `Python was stopped (${tripped}). Approve again to continue.`);
  if (running) return refuse("busy", "Another Python run has not finished.");
  const problem = inputProblem(code, files, timeoutMs);
  if (problem) return refuse("input", problem);
  running = true;
  try {
    const packages = packagesFor(code);
    let assets;
    try {
      assets = await loadAssets(packages);
    } catch (error) {
      return refuse("unavailable", `The Python files are missing or changed: ${error.message}`);
    }
    const result = await runInFrame({ code, files, assets, packages, timeoutMs, onOutput });
    if (BREACHES.has(result.reason)) tripped = result.reason;
    return result;
  } finally {
    running = false;
  }
}

function inputProblem(code, files, timeoutMs) {
  if (typeof code !== "string" || code.length > MAX_CODE) return "The code is not text or is too long.";
  if (!(timeoutMs > 0 && timeoutMs <= MAX_TIMEOUT_MS)) return `The time limit must be 1 to ${MAX_TIMEOUT_MS} ms.`;
  let size = 0;
  for (const [name, content] of Object.entries(files)) {
    if (!FILE_NAME.test(name) || name === "." || name === "..") return "A file name is not allowed.";
    if (typeof content !== "string" && !(content instanceof Uint8Array)) return "A file is neither text nor bytes.";
    size += content.length;
  }
  return size > MAX_FILES ? "The files are too large." : "";
}

/** The packages whose name appears in the code, with everything they need. A name in a comment only costs time. */
function packagesFor(code) {
  const found = new Set(Object.keys(PACKAGES).filter((name) => new RegExp(`\\b${name}\\b`).test(code)));
  for (const name of found) PACKAGES[name].needs.forEach((other) => found.add(other)); // also visits what it adds
  return [...found];
}

async function loadAssets(packages) {
  const wheels = packages.map((name) => [PACKAGES[name].file, PACKAGES[name].integrity]);
  const entries = [...Object.entries(FILES), ...wheels].map(async ([name, integrity]) => {
    const response = await fetch(`/pyodide/${name}`, { integrity, credentials: "omit", redirect: "error" });
    if (!response.ok) throw new Error(`${name} (${response.status})`);
    return [name, await response.arrayBuffer()];
  });
  return Object.fromEntries(await Promise.all(entries));
}

/** Returns true when a message from the frame has exactly the shape this page expects. */
function isMessage(data) {
  if (data === null || typeof data !== "object") return false;
  switch (data.type) {
    case "ready":
      return true;
    case "output":
      return (data.stream === "stdout" || data.stream === "stderr") && typeof data.text === "string" && data.text !== "";
    case "done":
      return typeof data.ok === "boolean";
    case "stop":
      return ["memory", "output", "violation", "malformed", "unavailable"].includes(data.reason) &&
        typeof data.detail === "string" && data.detail.length <= MAX_DETAIL;
    default:
      return false;
  }
}

function runInFrame({ code, files, assets, packages, timeoutMs, onOutput }) {
  return new Promise((resolve) => {
    const output = { stdout: "", stderr: "" };
    const frame = document.createElement("iframe");
    let ready = false;
    let loaded = false;
    let timer;

    const finish = (reason, detail = "") => {
      window.clearTimeout(timer);
      window.removeEventListener("message", receive);
      frame.remove(); // also destroys the worker, whatever it is doing
      if (detail) output.stderr += `${output.stderr && "\n"}[sandbox] ${detail}`;
      resolve({ ok: reason === "", ...output, reason });
    };

    const receive = ({ source, data }) => {
      if (source !== frame.contentWindow) return;
      if (!isMessage(data)) return finish("malformed", "Stopped: the sandbox sent a message of the wrong form.");
      if (data.type === "stop") return finish(data.reason, `Stopped (${data.reason}): ${data.detail}`);
      if (data.type === "ready") {
        if (ready) return finish("malformed", "Stopped: the sandbox sent a message out of order.");
        ready = true;
        window.clearTimeout(timer);
        timer = window.setTimeout(() => finish("timeout", `Stopped: longer than ${timeoutMs} ms.`), timeoutMs);
        return;
      }
      if (!ready) return finish("malformed", "Stopped: the sandbox sent a message out of order.");
      if (data.type === "done") return finish(data.ok ? "" : "error");
      if (output.stdout.length + output.stderr.length + data.text.length > MAX_OUTPUT) {
        return finish("output", `Stopped: more than ${MAX_OUTPUT} characters of output.`);
      }
      output[data.stream] += data.text;
      onOutput?.({ stream: data.stream, text: data.text });
    };

    window.addEventListener("message", receive);
    timer = window.setTimeout(() => finish("unavailable", "Python did not start."), LOAD_MS);
    // Never add allow-same-origin: it would give the code this app's cookies, storage and API.
    frame.setAttribute("sandbox", "allow-scripts");
    frame.referrerPolicy = "no-referrer";
    frame.hidden = true;
    frame.addEventListener("load", () => {
      if (loaded) return finish("violation", "Stopped: the sandbox page went to another address.");
      loaded = true;
      // An opaque origin cannot be named, so "*" is the only possible target.
      frame.contentWindow.postMessage(
        { code, files, assets, packages: packages.map((name) => ({ name, ...PACKAGES[name] })), maxOutput: MAX_OUTPUT, maxMemory: MAX_MEMORY },
        "*", Object.values(assets));
    });
    frame.src = "/sandbox.html";
    document.body.append(frame);
  });
}
