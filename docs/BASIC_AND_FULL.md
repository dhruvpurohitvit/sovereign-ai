# The Set-up page: SQLite or PostgreSQL, browser or Docker

**Status: built (phase 9).** Everything is off until you, the owner, switch it on. You can switch back at any time.

## In plain words

Sovereign needs two things from your computer: a place for your chats, and a safe box in which code runs. For both there is a simple choice and a bigger one.

| | Simple (Basic) | Bigger (Full) |
|---|---|---|
| Database | **SQLite**: one file | **PostgreSQL**: a database program on this computer |
| Code | **Python in the browser** | **Docker**: Python, JavaScript, Java, C and C++ |
| To install first | Nothing | PostgreSQL and Docker Desktop, once, by you |

SQLite is a notebook in a drawer. PostgreSQL is an office with a clerk. For one laptop the notebook is not worse and not slower, so it stays the default.
Choose PostgreSQL when you already use it, or want its tools for looking after data.

## Switch to PostgreSQL, step by step

Open Sovereign on the computer it runs on (`http://localhost:8000`), and choose **Set-up**.

1. Press the switch **PostgreSQL**. *You see* a small form.
2. Type the password you chose when you installed PostgreSQL, **or** paste a server link such as `postgresql://user:password@localhost:5432/database`.
3. Press **Connect**. *You see* "PostgreSQL is in use now", and how many rows were copied. Nothing has to be restarted, and you stay signed in.

What happened behind the button:

1. Sovereign signed in once with your password and made a user and a database only for itself, with a long random password. **Yours is not kept.**
2. It copied every table while nobody else could write, read every row back and compared it with the original.
3. Only then it switched. If anything had been different, nothing would have changed.

**Back again:** press the same switch. **The old copy** stays until you press **Delete the old copy**. Do that when you are content, because a chat you delete later is still in the old copy.

## Switch on Docker, step by step

1. Install Docker Desktop yourself, once. It has its own licence question and needs an administrator.
2. On **Set-up**, press the switch **Docker**. *You see* "Opening Docker". From now on Sovereign opens Docker by itself when code is to run.
3. Switch on the languages you want. Only those are downloaded:

| Language | Takes about |
|---|---|
| Python | 83 MB |
| JavaScript | 232 MB |
| Java | 552 MB |
| C and C++ | 2.1 GB |

4. Ask in the chat, for example "Write and run Python that adds 1 to 10". *You see* the result and the sentence "It ran in Docker on this computer, without network and without your files."

Without Docker, the answer shows Python with a button, and it runs in your browser.

**Is my data safe there?** Each run gets a new box that is thrown away. It has no network, cannot see your files, and has limits on time, memory and output. Every run is written to the
audit log before it starts; the last ten are shown on the page. The code itself is not written there.

## The same with commands

Stop Sovereign first for `full` and `basic`.

| Command | Does |
|---|---|
| `python sovereign.py docker python java` | Downloads the boxes for these languages. Without a name: all |
| `python sovereign.py full` | Boxes for Docker, then asks for the password of PostgreSQL and moves the data |
| `python sovereign.py basic` | Moves the data back into SQLite |

For a server without a screen, `SOVEREIGN_DATABASE_URL` names the PostgreSQL to use. It starts empty: use the page or the commands to bring data along.

## For developers

| Part | Where |
|---|---|
| The one door to the database, for both kinds | `backend/store.py` |
| Copy, compare, switch, old copy, command line | `backend/move.py` |
| Where code runs, opening Docker, downloads | `backend/code_runner.py` |
| Routes and page | `backend/routes_setup.py`, `frontend-react/src/features/setup/` |
| Tests | `tests/test_move.py`, `tests/test_setup_page.py`, and the database tests a second time on PostgreSQL |

- **Connector:** `pg8000`, BSD-3-Clause. It is written in Python only, so the outbound firewall sees its connections. The better known `psycopg` is LGPL, and its compiled part would pass the firewall unseen.
- **One writer at a time** is kept on PostgreSQL, with an advisory lock. The code relies on it: what it checked first is still true when it writes. So PostgreSQL does not make writing faster today.
- **A late writer gets an error.** After a move, triggers in the SQLite file (or a renamed schema in PostgreSQL) refuse changes, so nothing is written where nobody would look.
- **Backups are the same file for both.** One made with PostgreSQL can be restored with SQLite, and the other way round.
- **Stay SQLite in both:** the throwaway databases for questions about CSV files, the word index, and `websearch.db`. The document index stays Chroma. Files stay in `workspace/`.

## Rules it keeps

- Only a PostgreSQL **on this computer** is accepted, so chats do not leave it.
- A password or link is accepted only from this computer itself, never over the network.
- The link with Sovereign's own password is sealed for your Windows account. On Linux and macOS only your account can read the file.
- If PostgreSQL is chosen but does not answer, Sovereign waits a minute, says so and stops. It never goes on with SQLite in silence, because chats would then lie in two places.
- Docker is opened only after you pressed the switch, and never stopped, restarted or reset.
- Images are named by digest, so nobody can swap them, and downloaded only after your click.

## What it does not do

- It does not install PostgreSQL or Docker for you.
- On Linux only an administrator can start Docker, so Sovereign asks you to do it.
- PostgreSQL keeps a journal in which deleted text can stay until it is overwritten. Its administrator can read everything in it. Data on the disk is not encrypted.
- PostgreSQL cannot store the character with the number zero. It becomes `�`.
