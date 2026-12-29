# The next plan

**Status: a plan, nothing here is built.** Written on 29 December 2026 from the owner's wishes. Rules: the least new code that fully works, one step at a time, one pull request each.

| Order | What | Why here | Needs from the owner |
|---|---|---|---|
| 1 | **Coding agent of our own** | The hard part, the safe adapter, exists already | Nothing |
| 2 | **Professional look** | Everyone sees it first | One choice between two or three designs |
| 3 | **Voice** | Needs a new program and a model | A yes to the download (about 190 MB) and to whisper.cpp |
| 4 | **Web search** | Set aside for later by the owner | Choice of the search provider |
| 5 | **Measurements** | Need the laptop to be idle | An hour without using the laptop |

## 1. A small coding agent of our own

The adapter (`backend/coder.py`) already copies the project, shows every changed line, asks for a yes and isolates the program. Missing is the agent itself.

- **Build:** one small Python program that speaks the adapter's language. It has four abilities: list files, read a file, propose a change, propose a command. It uses the local coder model.
- **Why not a copy of another agent:** the big ones expect the internet or a local web server, which our isolation forbids. Ideas may be learned from open source, but code is copied only under MIT, BSD or Apache, and its notice is kept. No licence can be removed.
- **Then** a page in the app: choose a folder, type the task, see the changes, press **Allow** or **Do not allow**.
- **Done when** it fixes a small bug in a sample project with the real model, and the hostile-agent tests still pass.

## 2. A professional look

- **First** two or three designs of the main screen as pictures. The owner chooses one before any code changes.
- A calm, neutral style with one accent colour instead of the green glow. Plain words, real icons, no emoji.
- **Navigation on the left** in groups: Work (chats, projects), Models, Tools, People, Settings. Today up to eleven names stand in one row.
- One set of buttons, cards, tables and messages for every page. Light and dark.
- Small movements only where they explain something, and none when the system asks for less motion.
- **Done when** each page works at phone and desktop width, with the keyboard, and with enough contrast.

## 3. Voice

- Speech to text on this computer with a small model, started like every other program without network.
- Hold a button, speak, check the text, send. Reading answers aloud uses the voice of Windows.
- **Done when** it works with the Wi-Fi off, and nothing risky happens without the usual question.

## 4. Web search, later

A search provider is the service that looks up the words, such as a search engine with an interface for programs, or a SearXNG server of your own. The page, the approval and the log exist. The provider decides who sees the question.

## 5. Measurements and real trials

Speeds of the models, 1 to 20 agents at once, a restore through the app, an install without internet, opening a closed Docker, a real download of a language.
