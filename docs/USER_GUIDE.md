# User guide: click by click

Every part has the same form: **do this**, then **you see this**. Names in **bold** are the words on the screen.
Not installed yet? [SETUP.md](SETUP.md).

[1 First start](#1-the-first-start) · [2 The screen](#2-the-screen) · [3 Chat](#3-ask-something) · [4 Documents](#4-ask-about-a-document) ·
[5 Tables](#5-ask-about-a-table) · [6 Python](#6-run-python) · [7 Phone](#7-use-your-phone) · [8 Friends](#8-invite-friends) ·
[9 Models](#9-choose-a-model) · [10 Tools](#10-let-the-ai-use-tools) · [11 Apps](#11-let-the-ai-use-an-app-such-as-spotify) ·
[12 Chrome](#12-let-the-ai-use-chrome) · [13 Stop](#13-the-emergency-stop) · [14 Backup](#14-back-up-delete-and-restore) ·
[15 Proof](#15-check-the-privacy-yourself) · [16 Settings](#16-settings)

## 1. The first start

1. Start Sovereign: double-click **Start Sovereign.bat**. *You see* the app window with "Create the owner account."
2. Fill in **Display name**, **Email**, **Username** and **Password** (8 characters or more), and the password again. The email address stays on this computer.
3. Press **Create account**. *You see* the chat page. You are now the **owner**. Nobody else can sign up unless you invite them.

Next time: **Sign in to continue**, then username and password.

## 2. The screen

The row at the top has the pages:

| Page | For | Who sees it |
|---|---|---|
| **Workbench** | The chat | Everyone |
| **Model hub** | Download and compare AI models | Owner |
| **Projects** | A list of your projects | Everyone |
| **Phone & devices** | Connect a phone, sign devices out | Everyone |
| **Host** | Invite people and set their limits | Owner |
| **Tools** | What the AI may use, and the app switch | Owner |
| **Data & backup** | Delete old things, back up, restore | Owner |
| **Proof** | What was blocked, and a self-test | Owner |
| **System status** | Graphics card, model engine | Owner and members |
| **Settings** | Profile, look, password | Everyone |

## 3. Ask something

1. Open **Workbench**. Click in the box "Ask Sovereign AI anything..."
2. Type *Explain gravity in three sentences* and press **Enter** (Shift+Enter makes a new line; on a phone use the **↑** button).
3. *You see* what the computer is doing, then the answer word by word.

- **🧠 Think deeply**: tick it for maths or hard logic. Slower, often better.
- **Cancel request** stops an answer that is still being made.
- **+ New session** starts a fresh chat. The AI does not remember the old one there.
- **Model settings** on the left: leave **Auto-detect** if you are not sure. *Temperature* 0 is strict, 1 is creative.

**Open an older chat.** Your chats are listed in the **Workbench** under **+ New session**, last used first. Press one and *you see* its messages again. While an answer is being written, the list waits.

## 4. Ask about a document

1. Press **📎 File** and choose a PDF, TXT or MD file. *You see* its name in a small label. **×** removes it.
2. Type *What is the notice period?* and send.
3. *You see* an answer made from the passages that fit best. Open the document and check anything important.

On a phone, **📷 Camera** takes a picture of a page or receipt. Pictures go to a model that can see.

The document stays searchable in your later chats, and only for you.

## 5. Ask about a table

1. Attach a **CSV** file. In Excel: *Save as*, type *CSV*.
2. In the list that says **No tools**, choose **Use tools: tables (CSV)**. If it says a grant is missing, see [part 10](#10-let-the-ai-use-tools).
3. Ask *Which city sold the most?* *You see* the answer and, under it, **Tool steps** with the database query that was used.
4. If the query was right, press **Remember this query**. Similar questions then get it as an example. **Settings → Remembered table questions** removes it.

The query can only read. Your file is never changed.

## 6. Run Python

1. Ask *Write Python that adds up the numbers 1 to 100*.
2. Under the code press **Run in the browser**. The first time takes a few seconds: Python is being loaded.
3. *You see* the output below the code.

It can open the files attached to this chat by name, and it has numpy and pandas. It has no internet, and changes to files are not kept.
If code tries to break out, *you see* "Stopped" and the reason. **Allow again** permits another try. Press it only if you know why it stopped.

## 7. Use your phone

1. Phone and computer must be on the same Wi-Fi.
2. On the computer: **Phone & devices → Show pairing QR code**.
3. Scan it with the phone's camera and open the link. *You see* the app on the phone, already signed in.

The code works once and for 5 minutes. To disconnect a lost phone: **Phone & devices → Signed-in devices → Sign out**.
From outside your home, use Tailscale: [Phone and sharing](PHONE_AND_SHARING.md#away-from-home-tailscale-recommended).

## 8. Invite friends

1. **Host → Invite someone**. Fill in who it is for, when it expires, how many **People**, and **Messages / day**.
2. Decide whether they may upload files and run code. Press **Create invite**.
3. *You see* a link and a QR code, once. **Copy link** and send it.
4. Your friend opens it, reads the privacy notice, chooses a username and password and presses **Join**.

On the same page you can pause everyone, block uploads, turn a person off or delete them with all their data.
In **private mode**, the default, you see how much guests use it, not what they write. In **team mode** you can read it, and they must agree first.

## 9. Choose a model

**Model hub → Models for this computer** lists what fits, with size, licence and speed. A card you cannot press does not fit your computer.
Press one to download it. This is one of the few moments when the internet is used, and it is written to the log.
"Estimated" speeds are calculated. "Measured" ones were tested on your machine.

## 10. Let the AI use tools

A tool is an ability, such as "search my documents". Nobody has any at first.

1. **Tools → Tools**. Each card names the tool and what it needs, for example *needs read*.
2. Choose **Person** and **May**, perhaps **Until**, and press **Grant**. *You see* a line with the name and a button **Take back**.
3. In the chat, choose **Use tools: choose for me**, or a certain kind, and ask.
4. Under the answer, **Tool steps** lists each tool, allowed or refused, and why.

**Tool servers from other people (MCP)** are programs that add more tools. Add one only if you trust its maker. You see the program and each tool's
description, and must approve them one by one. If the program changes later, it switches itself off until you look again.

## 11. Let the AI use an app, such as Spotify

Only on Windows, only for the owner, and only in *Personal* mode ([how](SETUP.md#choose-the-profile)).

1. Open Spotify yourself.
2. **Tools → Let the AI use apps on this computer**. Press the big switch. *You see* **On**.
3. Open **Allow an app that is open now**, find Spotify and press **Allow this app**. If it is missing, press **Look again**.
4. **Ask me before**: *every action*, or *risky actions only*. The second does not ask for search, play, pause or tabs.
5. In the chat press **+ New session**, choose **Use tools: apps on the host's computer** and type *Search Spotify for Yellow by Coldplay and play it*.
6. For anything else *you see* a box: "Let the AI press this?" with the app, the window and the button. **Allow once** or **Do not allow**.
   No answer within 90 seconds counts as no.

Start a new session for each app task. Once the AI has read a window, that chat counts as containing outside text and cannot control apps again.

It never touches Wi-Fi, Bluetooth, VPN, firewall or shutting down. Your own browsers, terminals and Windows Settings cannot be allowed.
It cannot use apps that do not name their buttons, which includes many games. Do not use it for payments, bank apps or messages that matter.

## 12. Let the AI use Chrome

It uses a **separate** Chrome window with an empty profile. It has none of your sign-ins, history or passwords.

1. Allow **Separate Chrome.exe** in the same list as in part 11. It is there when Chrome is installed, and need not be open.
2. In a new session choose **Use tools: apps on the host's computer** and type, for example:
   - *Open wikipedia.org in Chrome, search for Alan Turing and tell me when he was born*
   - *Search Chrome for train museums and open the first result*
3. *You see* a new Chrome window open and work.

- What you ask for goes to the internet: the site, or the search service DuckDuckGo. Do not put private words in it.
- Links open without a question. Every other button on a page is asked about.
- "First result" can be an advertisement.
- If you sign in to a site in that window, the AI can use that sign-in too. Better not.

### Speak instead of typing

Only on Windows and in *Personal* mode ([how](SETUP.md#choose-the-profile)). Guests cannot use it. English only.

1. **Set-up → Voice**: press the switch. The first time it downloads a speech program and its model, about 198 MB. *You see* **Ready**.
2. In the **Workbench** press **Voice** in the message box and allow the microphone. *You see* **Listening**.
3. Speak, then pause for a second. Your words appear in the chat as a sent message, and the answer is read aloud. While it works or reads, it does not listen.
4. Name an app you have allowed, such as *Search Spotify for Yellow by Coldplay and play it*, and Sovereign uses that app, in a new chat.
   Risky actions still wait for your click on **Allow once**. You cannot allow anything by voice.
5. Press **Voice** again to stop listening.

Every sentence is sent as it was understood, without a second look, so check what it wrote. On a phone it needs the https address, because browsers give the microphone to no other page.

## 13. The emergency stop

While a tool program or app control runs, *you see* a bar at the top with **Stop all tools now**. It ends isolated programs and app control, and nothing new
starts until you press **Allow tools again**, even after a restart. What an app has already done cannot be undone, and a song keeps playing.

## 14. Back up, delete and restore

**Back up.** **Data & backup → Make a backup**. Type a passphrase of 12 characters or more, twice. *You see* a file name: press it to download, and keep
the copy on another disk. **Nobody can recover a lost passphrase.**

**Delete old things.** Under **How long to keep things** enter days and press **Save**. Nothing is deleted yet. *You see* how much is older. **Delete these now** deletes it for good.

**Restore.** Choose the backup, type its passphrase and press **Check and unpack**. *You see* a command. Quit Sovereign and run it in the folder shown. Your present data is
moved aside, not deleted.

## 15. Check the privacy yourself

1. **Proof**. The table **Now** shows the firewall, the model program, web search, profile and audit log.
2. Press **Run the self-test**. The app really tries to break its own rules, for up to a minute.
3. *You see* each attempt with *passed*, *FAILED* or *not tested here*, and why. "Passed" means the attempt was stopped.
4. **Download the report** gives you a page to show others. It also lists the known gaps.

## 16. Choose the database and where code runs

Only the owner sees the page **Set-up**.

- **PostgreSQL**: press the switch, type its password or paste a link, press **Connect**. *You see* how many rows were copied. The same switch goes back to SQLite.
- **Docker**: press the switch, then the languages you want. *You see* **Ready** when a language is downloaded.

All steps: [BASIC_AND_FULL.md](BASIC_AND_FULL.md).

## 17. Settings

**Settings** has your profile, the look (light or dark), chat defaults and **Change password**. Changing the password signs out all your other devices.

## Good habits

- Check answers that matter. The AI can be wrong and sound sure.
- Do not keep the Sovereign folder in OneDrive, Dropbox or Google Drive: they would upload your chats.
- Turn on BitLocker (Windows) or FileVault (Mac), because chats are stored unencrypted on the disk.
- Make a backup before an update.
