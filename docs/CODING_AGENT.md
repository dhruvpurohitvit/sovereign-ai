# The coding agent

`python sovereign.py code <folder> --agent <program> [arguments]` starts a coding agent that proposes changes. Nothing
happens without your yes. The code is `backend/coder.py`.

**State: the adapter works and is tested with a small fake agent. No real coding agent has run in it. OpenCode is not
installed, and it cannot work under these rules without a decision (see below).**

## What happens

1. The folder must be the main folder of a git repository with at least one commit. Sovereign's storage folder is refused.
2. The last commit is copied to a temporary folder. The agent can read this copy and never write it. It does not see
   your folder, so changes you have not committed and files such as `.env` stay out of its reach.
3. The agent runs isolated, without network (`backend/isolation.py`). Its only way out is its stdin and stdout.
4. When it wants to write a file, you see every changed line. When it wants to run a command, you see the program and
   each argument. Only the word `yes` allows it, once.
5. An approved file becomes a commit on a new branch, `sovereign-code-<date>-<time>-<random>`. Your files, your index
   and your current branch do not change, and nothing is pushed. The branch exists only once something was approved.
6. An approved command runs isolated as well: no network, and it can read the copy but not change it.

At the end you are told how to look at the branch, merge it or delete it.

## What is not possible

- Commands cannot write into the folder, so builds and formatters that do will fail. Otherwise files would change that
  nobody was shown.
- Files cannot be deleted or renamed. ACP has no request for that.
- Left out of the copy, and protected from being replaced: links, submodules, files over 5 MB, names that mean something
  else on Windows, and settings of coding agents (`AGENTS.md`, `CLAUDE.md`, `opencode.json`, `.opencode` and others).
- Git LFS files appear as their short pointer text, and line ends as they are stored in git.
- Worktrees and submodules (where `.git` is a file) and the reftable format are refused.
- Not on macOS, where programs cannot be isolated.

## The model

An isolated program cannot reach Ollama on 127.0.0.1:11500. The adapter passes questions on instead, as an ACP extension
([extension methods start with an underscore](https://agentclientprotocol.com/protocol/v1/extensibility.md)):

    agent → Sovereign   {"id": 1, "method": "_sovereign/model",
                         "params": {"sessionId": "…", "messages": [{"role": "user", "content": "…"}], "tools": []}}
    Sovereign → agent   {"id": 1, "result": {"message": {"role": "assistant", "content": "…", "tool_calls": []},
                                             "stopReason": "stop"}}

Only messages and tool descriptions pass. The model (Sovereign's `coder` role), its address and its settings, with a
context of 16384 tokens, are chosen by the adapter. If `OLLAMA_HOST` names another computer, nothing starts.

## OpenCode

Read on 29 December 2026 in OpenCode's documentation and in the source of version 2.6.7. It was not run.

| Finding | Source | Consequence |
|---|---|---|
| Its ACP connection only has session updates, permission requests, extension notifications and questions. It reads no file or terminal ability of the client | [connection.ts](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/cli/src/acp/connection.ts), [capabilities.ts](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/cli/src/acp/capabilities.ts) | It asks "may I?" and then seems to write and run by itself. The adapter answers no, and the isolation would stop the write |
| The permission request shows a difference only when one could be made | [permission.ts](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/cli/src/acp/permission.ts) | The request alone is not a safe basis for a yes |
| Models are reached by HTTP. No stdio transport is documented | [providers](https://opencode.ai/docs/providers/) | It needs a small bridge inside the isolation that turns HTTP into `_sovereign/model` |
| `opencode acp` starts a second process, `serve --stdio --port 0`, and talks to it by HTTP | [acp.ts](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/cli/src/commands/handlers/acp.ts), [standalone.ts](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/cli/src/services/standalone.ts) | See the next table |

Tested here with a small Python program in `backend/isolation.py`:

| System | A program connects to a port that it opened itself on 127.0.0.1 |
|---|---|
| Windows 11 | Works, while the computer's own ports stay unreachable. OpenCode and a bridge could work |
| Linux (Ubuntu in WSL 2) | "Network is unreachable": the isolation has no loopback at all. OpenCode's two processes could not talk to each other |

Git itself does not run isolated on every Windows: on GitHub's Windows Server machines it cannot open the NUL device
there, so `sovereign code` says so and does not start. Windows 11 works. Windows 10 is not tested.

### Choices for the owner

- **A. Throwaway copy (recommended).** OpenCode gets a second copy that it may write. After each answer the adapter
  compares it with the clean copy and shows every difference for a yes, as it does now. OpenCode's own commands run
  inside its isolation. This changes the rule "the agent never writes" to "the agent never writes anything that counts",
  and its commands would no longer be approved by code of ours. It also needs the bridge, and works on Windows only.
- **B. Another agent** that leaves files and commands to the client, as ACP offers. It still needs a way to send
  `_sovereign/model`. None was looked for.
- **C. A small loop of our own** that speaks this protocol to the local model. The plan says not to build an agent.

For Linux, A also needs a loopback inside the isolation, which is a change to `backend/isolation.py` and was not made.

### Configuration for OpenCode

**Not verified: not by a packet capture, and not by starting OpenCode.** To be written to
`<home>/.config/opencode/opencode.json`, where `<home>` is the private folder that the adapter gives the agent:

```json
{
  "$schema": "https://opencode.ai/config.json",
  "update": "disable",
  "snapshots": false,
  "model": "sovereign/local",
  "providers": {
    "sovereign": {
      "name": "Sovereign",
      "package": "@opencode/ai/providers/openai-compatible",
      "settings": { "baseURL": "http://127.0.0.1:PORT_OF_THE_BRIDGE/v1" },
      "models": { "local": { "name": "Local model", "limit": { "context": 16384, "output": 4096 } } }
    }
  },
  "permissions": [
    { "action": "*", "resource": "*", "effect": "ask" },
    { "action": "webfetch", "resource": "*", "effect": "deny" },
    { "action": "websearch", "resource": "*", "effect": "deny" },
    { "action": "external_directory", "resource": "*", "effect": "deny" }
  ],
  "policies": [
    { "action": "provider.use", "resource": "*", "effect": "deny" },
    { "action": "provider.use", "resource": "sovereign", "effect": "allow" },
    { "action": "integration.connect", "resource": "*", "effect": "deny" },
    { "action": "integration.use", "resource": "*", "effect": "deny" },
    { "action": "websearch.use", "resource": "*", "effect": "deny" },
    { "action": "mcp.use", "resource": "*", "effect": "deny" },
    { "action": "plugin.use", "resource": "*", "effect": "deny" },
    { "action": "skill.use", "resource": "*", "effect": "deny" },
    { "action": "experimental.server.pair", "resource": "*", "effect": "deny" }
  ]
}
```

Documentation: [update, snapshots](https://opencode.ai/docs/config/), [providers](https://opencode.ai/docs/providers/),
[model and limits](https://opencode.ai/docs/models/), [permissions](https://opencode.ai/docs/permissions/),
[policies](https://opencode.ai/docs/policies/) (a repository cannot weaken them),
[server.pair](https://opencode.ai/docs/enterprise/).

- Cloud models: refused by `policies`. `OPENCODE_DISABLE_FREE_MODELS=1` also
  [hides the free ones](https://opencode.ai/docs/enterprise/).
- Updates: `"update": "disable"`. It counts only in the global file, which this is.
- Telemetry: the export is off while [`OTEL_EXPORTER_OTLP_ENDPOINT` is not set](https://opencode.ai/docs/troubleshooting/),
  and the isolation passes no variable on. No statement about other telemetry was found.
- The model list: the source fetches it from `models.opencode.ai`, again every 5 minutes, and falls back to a bundled copy
  ([models-dev.ts](https://github.com/anomalyco/opencode/blob/v2.6.7/packages/core/src/models-dev.ts)). No official setting
  to stop it was found. Third-party guides name `OPENCODE_DISABLE_MODELS_FETCH=1`; that is not confirmed for 2.6.7.

These settings are the second line. The first is the isolation, which does not depend on OpenCode doing what it says.
