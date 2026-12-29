# Next step: Basic and Full set-up

**Status: a plan.** Built so far: only the command `sovereign docker`.

## In plain words

Two versions of the same app:

| | Basic | Full |
|---|---|---|
| For | One person or a few friends | A team, or people who want everything |
| Database | SQLite, a file | PostgreSQL, a database server |
| Python | In the browser | In the browser and in Docker |
| To install | Nothing extra | Docker Desktop, once, by you |
| Works today | **Yes** | Docker works, with the command `sovereign docker`. PostgreSQL does not |

SQLite is a notebook in a drawer: simple, and one person writes at a time. PostgreSQL is an office with a clerk: more to run, and many people can be served at once.
For one laptop the notebook is not worse, so Basic stays the default and stays supported.

## What the user will see

A new owner page, **Set-up**, with two cards:

1. **Basic**: "Active".
2. **Full**: a button **Check this computer**. *You see* what is there and what is missing, for example "Docker is not installed" with a link.
3. **Set up Full**: *you see* the size of the downloads and confirm. Each step gets a tick: images, database, tables, test.
4. **Switch to PostgreSQL**: Sovereign makes a backup, copies the data, compares the numbers of rows, and restarts.
5. **Back to Basic**: the same way back.

The same in a terminal, one command each:

| Command | Does |
|---|---|
| `sovereign docker` | **Works today:** checks Docker and fetches the images. Later also the database |
| `sovereign full` | Everything from `sovereign docker`, then starts the database and switches over |
| `sovereign basic` | Switches back to SQLite |

**What one button cannot do.** Docker Desktop has its own licence question, needs an administrator and often a restart. The user does that part. Everything after it is one button.

## How it will be built

| Step | Work | Finished when |
|---|---|---|
| 1 | One module, `backend/store.py`, through which all code reaches the database | No other file opens the app's database itself |
| 2 | A second version of it for PostgreSQL, chosen by `SOVEREIGN_DATABASE_URL` | The same tests pass on both |
| 3 | GitHub runs the tests on SQLite **and** PostgreSQL | Green on both |
| 4 | Copy tool, SQLite to PostgreSQL and back | Row counts and samples agree, and it can be repeated |
| 5 | A compose file for the database: fixed image digest, reachable from this computer only, random password | The attack tests find no open port on the network |
| 6 | The page and the commands | Tried on a clean Windows computer |

After this, switching is meant to take a few minutes, most of it download. That is a goal, not a measurement. Building it is much more than a two-minute change, for these reasons:

- **15 files** use SQLite directly today: accounts and chats, jobs, invites, grants, tool servers, allowed apps, retention, backup, web search, remembered queries, keyword search and table queries.
- They use words only SQLite knows, such as `INSERT OR REPLACE`, `AUTOINCREMENT`, `PRAGMA` and `BEGIN IMMEDIATE`.
- **Backup** copies a file today. A server needs its own dump and restore.

**What stays on SQLite in both versions:** the throwaway databases for questions about CSV files, because their read-only protection depends on SQLite, and at first the keyword index.

## Rules it must keep

- The database accepts connections from this computer only, with a random password that is not in the code.
- Images are named by digest and fetched only after a click.
- Sovereign does not start, stop or reset Docker Desktop.
- If PostgreSQL is chosen but cannot be reached, the server says so and stops. It never falls back to SQLite in silence, because chats would then lie in two places.

## Decisions for the owner

| Question | Recommendation |
|---|---|
| Which connector? The licences differ, and the best-known one (psycopg) is LGPL | One with a BSD, MIT or Apache licence, for example `pg8000` or `asyncpg`. Check the licence again when it is added |
| Move the document index as well? | Not at first. Chroma works in both versions |
| May the database image be downloaded? | Yes, once, after a click that shows its size |
