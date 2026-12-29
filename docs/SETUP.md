# Set-up guide

## What you need

| | Least | Comfortable |
|---|---|---|
| Computer | Windows 10/11 or Linux. On macOS only installing and starting was checked | Windows 11 |
| Graphics card | None (slow) | NVIDIA with 8 GB or more |
| Free disk | About 10 GB for programs and one model | 30 GB |
| Internet | Only for set-up and model downloads | |

The disk sizes are rules of thumb. The Model hub shows the real size of each model before you download it.

You do **not** need Docker, a database server, Git or Python beforehand.

## Which version do I get?

The one-line set-up installs the branch `main`. The phases 0 to 8 described in these documents are finished on the branch `integration`
and wait in pull requests. After they are merged, both are the same.

**Newest version, as a developer** (needs Git and Python 3.11 or newer):

```powershell
git clone -b integration https://github.com/dhruvpurohitvit/sovereign-ai C:\Sovereign
```

```powershell
cd C:\Sovereign; python sovereign.py
```

**Version in `main`, one line** (Windows PowerShell):

```powershell
irm https://raw.githubusercontent.com/dhruvpurohitvit/sovereign-ai/main/install.ps1 | iex
```

On Linux or macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/dhruvpurohitvit/sovereign-ai/main/install.sh | bash
```

## What happens the first time

1. A window with text opens. It makes a private Python folder (`.venv`) and installs the packages. This takes minutes, once.
2. It builds the web page. If Node.js is missing, it offers to install it. Answer **Y**.
3. It installs Ollama if it is missing.
4. On Windows a blue or grey **administrator question** appears once. It adds firewall rules that keep the model program off the internet. Choose **Yes**.
   If you choose No, the model does not start, because its isolation cannot be proven.
5. It names models that fit your graphics card and asks whether to download one. That is several GB.
6. It asks whether friends outside your Wi-Fi should reach you. **No** is the safe answer. You can change it later.
7. The app opens in its own window and asks you to **create the owner account**. There is no default password.

Windows may also ask whether Python may use the network. Allow **private networks** if you want to use your phone.

Later: double-click `Start Sovereign.bat` (or run `./start.sh`). An icon near the clock shows that it runs; its menu has **Quit**.

## Choose the profile

*Confidential* is the default and needs nothing. For voice, app control, tool servers or web search, press the button **Confidential** at the top right of the app and choose *Personal*. Only the owner can do it, and only on the computer Sovereign runs on. It lasts until Sovereign is closed. A click on **Personal** goes back at once.

To start in *Personal* every time without the button:

```powershell
$env:SOVEREIGN_PROFILE = "personal"; python sovereign.py
```

This lasts for that window. If Sovereign already runs, stop it first with `python sovereign.py stop`. Everything stays off until you turn it on in the app.

## Optional: Docker and PostgreSQL

Neither is needed. Install Docker Desktop or PostgreSQL yourself, then open **Set-up** inside Sovereign and press the switch. Each step, and the same as commands: [BASIC_AND_FULL.md](BASIC_AND_FULL.md).

## Commands

| Command | What it does |
|---|---|
| `python sovereign.py` | Start |
| `python sovereign.py status` | Is it running, and at which addresses |
| `python sovereign.py stop` | Stop |
| `python sovereign.py setup` | Install or update only |
| `python sovereign.py autostart on` | Start with the computer |
| `python sovereign.py docker [language ...]` | Download the boxes in which Docker runs code |
| `python sovereign.py full` | Docker boxes, and all data moved to PostgreSQL |
| `python sovereign.py basic` | All data back into SQLite |
| `python sovereign.py code <folder> --agent <program>` | The coding agent, see [CODING_AGENT.md](CODING_AGENT.md) |

All settings are listed in the [reference page](REFERENCE.md#configuration).

## When something does not work

| You see | Reason | Do this |
|---|---|---|
| Slow answers, one word at a time | The model does not fit the graphics card | Model hub: choose a smaller one |
| "This program is not isolated", or the model does not start | The firewall rule is missing or Windows Firewall is off | Run `python sovereign.py setup` and approve the question |
| The phone cannot open the page | Other Wi-Fi, or Python not allowed in private networks | Same Wi-Fi, then allow it in Windows Firewall |
| "Docker is not available" | Docker is closed or missing | **Set-up**: press **Open Docker now**, or switch Docker off and use the browser |
| "password authentication failed" for PostgreSQL | Another password was chosen at its installation | Windows: `python scripts/reset_postgres_password.py` sets a new one |
| "PostgreSQL does not answer" | It is stopped, or uses another port | Start the PostgreSQL service in Windows, or open **Another port** in the form |
| Sovereign stops at the start and names PostgreSQL | It was chosen, and does not answer | Start PostgreSQL, then Sovereign. Your chats are there, not in the old file |
| Tools page says an app cannot be allowed | It is on the "never" list | Intended, see [SECURITY.md](SECURITY.md#control-of-apps) |
| The app list on the Tools page is empty | Profile is Confidential, the switch is off, or the app is closed | Personal profile, switch on, open the app, **Look again** |
| Forgotten password | There is no mail reset | The owner can delete a member's account. For the owner, only a backup with a known password helps |
| The server refuses to start after a restore | The restore was interrupted | Run the restore command again. The message shows it |

## Remove it

Quit from the icon, delete the folder, and remove the firewall rules in an **administrator** PowerShell:

```powershell
Remove-NetFirewallRule -Group 'Sovereign AI'
```

Deleting the folder deletes all chats and documents. Make a backup first if you want to keep them.
