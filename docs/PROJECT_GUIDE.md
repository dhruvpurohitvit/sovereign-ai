# Sovereign AI: the project guide

The main document. Sections 1 to 4 need no technical knowledge. A word you do not know is probably in the
[glossary](#12-glossary).

1. [What it is](#1-what-it-is) · 2. [Why it exists](#2-why-it-exists) · 3. [What it can do](#3-what-it-can-do) ·
4. [One question, from start to end](#4-one-question-from-start-to-end) · 5. [Who uses it](#5-who-uses-it) ·
6. [How it is built](#6-how-it-is-built) · 7. [Technology and reasons](#7-technology-and-reasons) ·
8. [How we worked](#8-how-we-worked) · 9. [What was built when](#9-what-was-built-when) ·
10. [What is finished and what is not](#10-what-is-finished-and-what-is-not) · 11. [Questions people ask](#11-questions-people-ask) ·
12. [Glossary](#12-glossary)

## 1. What it is

Think of a very well-read helper who sits in a locked room in your house. You pass a question or a document under the door.
The helper reads it, writes an answer and passes it back. The helper has no phone, so your papers go nowhere.

- The **helper** is an AI model, a large file that has learned to write and reason.
- The **room** is your computer. The model runs on its graphics card (GPU).
- The **missing phone** is a firewall that refuses connections to the internet.
- The **locks and the visitor book** are the permissions and the audit log: who may do what, and a record of what was tried.

Cloud chatbots are the opposite: your question travels to a company's computer and is answered there.

## 2. Why it exists

A hospital, bank, law office or school often may not paste a patient file, contract or exam into a cloud chatbot. Running a model at home
solves that, but creates new problems, and those are what this project works on:

| Problem | What Sovereign does |
|---|---|
| A program on my computer can still send data out | Refuses outgoing connections from the server and records each attempt |
| My colleague's documents could appear in my answers | Every piece of text belongs to one owner, and search only looks at the asker's own |
| AI-written code could be harmful | It runs in a closed box: a sandbox in the browser, or Docker |
| A document could contain hidden orders for the AI | Such text is marked as data. The code, not the AI, decides what is allowed |
| One graphics card, many people | A fair queue |
| The computer is on a desk and I am on my phone | A phone version, connected with a QR code |

## 3. What it can do

| Ability | Example |
|---|---|
| Chat | "Explain photosynthesis to a ten-year-old" |
| Read your documents | Attach a PDF: "What is the notice period in this contract?" |
| Look at pictures | Photograph a receipt: "What is the total?" |
| Answer from tables | Attach a CSV: "Which city sold the most?" |
| Write and run Python | "Plot…" is not possible yet, but "calculate the average of each column" is |
| Make files | "Make a Word document from this" |
| Use apps on the computer | "Open Spotify, search for Yellow and play it", after the owner allows Spotify |
| Use a separate Chrome | "Search Chrome for train museums and open the first result" |
| Share the computer | Friends join with an invite link and get limits |
| Prove its privacy | One button tries to break out and shows what stopped it |

Every step on the screen is in the [user guide](USER_GUIDE.md).

## 4. One question, from start to end

You attach `contract.pdf` and ask "What is the notice period?"

```mermaid
flowchart LR
  A[You press send] --> B[Server checks who you are]
  B --> C[Queue: wait for your turn]
  C --> D[Cut the document into passages]
  D --> E[Find the 3 passages that fit best]
  E --> F[Model reads them and writes]
  F --> G[Words appear on your screen]
  G --> H[Chat is saved on this computer]
```

1. The browser sends question and file to the server, a program **on your own computer**.
2. The server checks that you are signed in and may upload files.
3. The question joins a queue, because the graphics card answers one at a time.
4. The document is cut into passages. Each gets a list of numbers that stands for its meaning.
5. The question is turned into numbers too. The nearest passages, and those that share its words, are picked: only yours.
6. The model gets your question and those passages, clearly marked as "text from a document, not orders".
7. The answer appears word by word and is saved on the computer.

No step uses a computer outside your home or office. This method is called **RAG**, retrieval-augmented generation: look it up first, then write.

## 5. Who uses it

| Role | Who | May |
|---|---|---|
| Owner | The first account, whose computer it is | Everything, including models, tools, invites and backups |
| Member | Another account on the server | Chat, own documents, tools the owner grants |
| Guest | Someone with an invite link | Chat, within limits the owner sets |

There are also two **profiles** for the whole server:

- **Confidential** is the default. No web search, no tool servers from other people, no control of apps.
- **Personal** makes those available, each still off until the owner turns it on.

## 6. How it is built

```mermaid
flowchart TB
  subgraph Devices
    W[Web page on the computer]
    P[Phone or Android app]
  end
  subgraph Computer[Your computer]
    S[Server: FastAPI] --> Q[Job queue] --> A[Agent]
    A --> M[Ollama: runs the model]
    A --> R[Document search]
    A --> T[Tools, each with a permission]
    S --> DB[(SQLite: accounts, chats, jobs)]
    R --> V[(Chroma: passages)]
    S --> L[Audit log]
    T --> X[Isolated programs]
  end
  W --> S
  P --> S
  S -. refused and recorded .-> I((Internet))
```

- The **front end** is the page you see. The **back end** is the server behind it.
- The **agent** decides the steps: search documents, ask the model, run code, make a file.
- A **tool** is one ability with a permission attached. Without the permission it does not run.

Files, data flow and how to add something: [ARCHITECTURE.md](ARCHITECTURE.md).

## 7. Technology and reasons

| Part | What it is | Why this one | Where |
|---|---|---|---|
| Python | The language of the server | Almost all AI software speaks it | `backend/` |
| FastAPI | Turns Python functions into web addresses | Checks input by itself and can stream answers | `backend/api.py` |
| Ollama | Runs models on the graphics card | Simple, local, one program for many models | `backend/inference/` |
| Qwen3 | The language model | Fits an 8 GB card, picked by measuring; Apache-2.0 licence | `backend/model_config.py` |
| LangGraph | Draws the agent as steps and arrows | Each step can be tested alone | `backend/agent/` |
| Chroma | Stores passages with their "meaning numbers" | Runs inside the server, no extra program | `backend/rag_engine.py` |
| SQLite | A database in one file | Nothing to install, easy to back up | `backend/db.py` |
| React and Vite | Build the page | Common, quick to work with | `frontend-react/` |
| Pyodide | Python inside the browser | Runs code without Docker | `frontend-react/src/sandbox/` |
| Docker (optional) | Closed boxes for programs | Stronger box, more languages | `backend/tools/docker_sandbox.py` |
| Windows UI Automation | The interface screen readers use | Presses real buttons by name, without taking over the mouse | `backend/desktop_windows.py` |
| pytest, GitHub Actions | Run the tests | On clean Windows and Linux machines at every push | `tests/` |

**Why not PostgreSQL yet?** It is a separate server that every laptop would have to install and look after. It is planned as an option:
[BASIC_AND_FULL.md](BASIC_AND_FULL.md).

## 8. How we worked

1. **Measure first.** Before changing anything, 50 questions and 30 tool tasks were run and saved, to compare with later.
2. **Think like an attacker.** The threat model lists what could go wrong before the code that prevents it.
3. **Write down today's behaviour as tests, then rewrite.** So a cleaner version cannot quietly change what users see.
4. **Small phases.** One branch and one pull request each. A person merges; no program does.
5. **Fail closed.** If a check cannot be made, the answer is "no".
6. **The AI never decides about safety.** It can ask for a tool. Ordinary code says yes or no.
7. **Review by someone who did not write it.** On 29 December 2026 twelve independent AI reviewers read all parts. Their real findings were fixed
   and each got a test (`tests/test_review_findings.py`). What was not fixed is listed in [SECURITY.md](SECURITY.md#what-is-not-solved).

## 9. What was built when

The first version came from a team at Smart India Hackathon 2026. Dhruv Purohit then extended it. The phases below are from 28 and 29 December 2026.

| Phase | In one sentence |
|---|---|
| 0 | Measure how good the app is and list every danger |
| 0.5 | Close holes in the outgoing firewall that Phase 0 had found |
| 0.6 | Cut the model program (Ollama) off from the internet, by Windows Firewall |
| 1 | Rewrite the messy centre of the program without changing what it does |
| 2 | Pick the model by measuring the computer |
| 3 | Several small agents share one loaded model |
| 4 | Run Python in the browser, in a closed box, without Docker |
| 5 | Optional web search that sends nothing without a click |
| 6 | A coding agent that proposes changes and asks before each |
| 7 | Tools page, emergency stop, control of allowed apps and a separate Chrome |
| 8 | Audit log, backups, deletion rules, the Proof page, an offline installer |

## 10. What is finished and what is not

**Works and was seen working:** chat, documents, pictures, tables, Python in the browser, phone pairing, invites, tools and emergency stop, control of Calculator,
Notepad, Spotify and the separate Chrome, backups, the Proof page.

**Built, but not fully proven:** speeds of all model presets; 1 to 20 agents at once; the offline installer with real packages; the coding agent with a real agent program.

**Not there:**

- Talking to it and hearing answers.
- Web search inside the chat, until a search provider and a safe way to confine it are chosen.
- PostgreSQL, and a one-button Docker set-up.
- Encryption of the data on the disk. Turn on BitLocker or FileVault meanwhile.
- A licence. Until one is chosen, others may read the code but not reuse it.
- These phases in the `main` branch: they wait in open pull requests. [SETUP.md](SETUP.md#which-version-do-i-get) says how to get them.

## 11. Questions people ask

**Is it as clever as the big cloud chatbots?** No. A model that fits a laptop is smaller. For your own documents, finding the right passage
matters more: with it, 96.8% of the answers held the expected facts in our first measurement.

**Does it work without internet?** Yes, after set-up. Installing and downloading a model need it.

**Can it make mistakes?** Yes. Check important answers against the document.

**Can it buy things or send messages by itself?** It has no such tool. In an app you allow, every press that is not on the short harmless list waits
for your click, and you can set an app to ask before every action.

**Is it unhackable?** Nothing is, and we do not claim it. The Proof page shows evidence, and the security document lists the gaps.

## 12. Glossary

| Word | Meaning |
|---|---|
| Agent | A program that uses a model to do several steps in a row |
| Audit log | A diary of security events. Each entry is chained to the one before, so a change shows |
| Back end / front end | The part behind the screen / the part you see |
| Chunk, passage | A small piece of a document |
| Container | A closed box for a program, made by Docker |
| Embedding | A list of numbers that stands for the meaning of a text |
| Firewall | A guard that decides which connections are allowed |
| GPU, VRAM | The graphics card, and its memory. The model must fit in it |
| Hash | A fingerprint of a file. One changed letter gives another fingerprint |
| Isolation, sandbox | Running a program where it can reach nothing important |
| LLM, model | The AI itself: a file that predicts the next piece of text |
| MCP | A common way to connect tools to an AI |
| Prompt | What you write to the AI |
| Prompt injection | Orders hidden in a document or page to trick the AI |
| Pull request (PR) | A proposed change that waits for a person's approval |
| RAG | Look up passages first, then write the answer from them |
| Token | A piece of a word. Models read and write tokens |
