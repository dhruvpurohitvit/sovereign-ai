# Phone, sharing and where messages go

Back to the [README](../README.md). These parts were moved here from it.

## Android app

The `android/` folder is a small native app. It is a full-screen window onto a host's Sovereign server, and it adds:

- a home-screen icon,
- the camera (full-size photos, kept private to the app),
- downloads of generated files,
- opening invite links shared from WhatsApp or other apps.

- **Get it:** every Sovereign server offers it at **`<server address>/app/android`**. The invite page shows a *Get the Android app* button on Android phones. It is also attached to each GitHub release.
- **Install:** Android asks you to allow installs from your browser once, because the app is not from the Play Store.
- **Connect:** paste the invite link, or long-press the link in WhatsApp → **Share** → **Sovereign AI**. The app remembers the server.
- **Build it yourself:** `cd android && ./gradlew assembleRelease` (JDK 17+ and the Android SDK). The APK is in `app/build/outputs/apk/release/`. Copy it to `downloads/Sovereign-AI.apk` to serve it. To sign with your own key, set `SOVEREIGN_KEYSTORE`, `SOVEREIGN_KEYSTORE_PASSWORD`, `SOVEREIGN_KEY_ALIAS` and `SOVEREIGN_KEY_PASSWORD`. Otherwise the debug key is used.

iPhones use the web app instead: open the invite link in Safari, then **Share → Add to Home Screen**.

## Use it from your phone

1. Make sure the phone and the computer are on the **same Wi-Fi**.
2. Start Sovereign (`Start Sovereign.bat` or `./start.sh`). It listens on the network and prints the phone address.
3. On the computer, open **Phone & devices → Show pairing QR code**.
4. Scan the code with the phone's camera. The phone is now signed in as you. No password typing.
5. In the chat, tap **📷 Camera**, take a photo and ask about it. The computer's GPU does the work; the phone shows each step and then the answer.

The pairing code works once and expires after 5 minutes. It travels in the URL fragment (`/#pair=…`), which browsers never send to servers or logs. You can sign out any device from **Phone & devices**.

### Away from home: Tailscale (recommended)

[Tailscale](https://tailscale.com) gives your devices a private network with HTTPS, without opening ports on your router:

```bash
tailscale serve --bg 8000                      # on the computer
export SOVEREIGN_PUBLIC_URL=https://<your-pc>.<tailnet>.ts.net
export AUTH_COOKIE_SECURE=true
python -m backend.serve
```

Over HTTPS the phone can **install the app to the home screen** (Chrome: ⋮ → *Add to Home screen*; Safari: Share → *Add to Home Screen*). It then opens full-screen like a normal app.

> Do not expose port 8000 directly to the internet. Use the same Wi-Fi or Tailscale.

## Share with friends

Your laptop becomes a small AI server for friends, classmates or a project group. They use it from their own phone or laptop, on any network, and your GPU does the work.

### 1. Give the server a public HTTPS address (free)

Friends are not on your Tailscale network, so use **Tailscale Funnel**. It publishes one port at a fixed `https://<your-pc>.<tailnet>.ts.net` address, with a real certificate. You don't need to open router ports or know your IP.

**Easiest:** run `python sovereign.py --internet` (or answer *yes* on first run). It installs Tailscale if needed, signs you in, turns Funnel on and uses that address everywhere. By hand:

```bash
# once: install Tailscale, sign in, and enable Funnel for your tailnet when it asks
tailscale funnel --bg 8000

export SOVEREIGN_PUBLIC_URL=https://<your-pc>.<tailnet>.ts.net
export AUTH_COOKIE_SECURE=true
python -m backend.serve
```

Stop sharing on the internet at any time with `tailscale funnel --bg off` (or `tailscale funnel reset`).

### 2. Invite people

Open **Host → Invite someone**. Set:

- a label (for example "Project group"),
- an expiry from 1 hour to 30 days,
- how many people may use the invite,
- their messages per day,
- whether they may upload photos and files, and whether they may run code.

You get a link and a QR code to send. The code is shown once and stored only as a hash. Invites can be revoked.

A friend opens the link, sees what they get and the privacy notice, picks a username and password, and is in. Their phone can install the app to the home screen like any other app.

### 3. Stay in control

| Control | What it does |
|---|---|
| **Pause guests** | Guests' messages wait (or are refused) while yours keep running. Use it when you need the GPU. |
| **Fair queue** | Your own messages go first. Guests then take turns, so one person sending 20 questions can't block everyone. |
| **Heat guard** | No new job starts above 83 °C. Jobs resume below 72 °C. Change these with `SOVEREIGN_GPU_PAUSE_C` / `SOVEREIGN_GPU_RESUME_C`, and add a pause between jobs with `SOVEREIGN_JOB_COOLDOWN_S`. |
| **Per-person limits** | Change a person's daily limit, block their uploads, turn them off (signs them out everywhere), or delete them with all their chats, files and indexed documents. |
| **Model and machine pages** | Only for you. Guests cannot pull models, load models, or see system pages. |

### Privacy: private mode and team mode

You pick one mode for the server, and every guest sees it before joining.

- **Private (default):** you see who used the server, how much, and when. You don't see what they wrote.
- **Team:** you can also read guests' conversations, for example in a project group where you help each other. When you switch to team mode, each guest must accept the new notice before they can send again. Chats from before they accept are not shown to you.

Guests can delete their own account and data at any time. Even in private mode, their messages are processed and stored on your laptop. Treat that data with care, and don't use team mode without telling people (the app makes sure they are told).

## Where your messages go (and where they don't)

A friend 20 km or 80 km away types a question on their phone. This is the whole trip:

1. **Phone → your laptop.** Encrypted with HTTPS. With Tailscale Funnel the encryption ends *on your laptop*: Tailscale's relay only passes along bytes it cannot read.
2. **Your laptop answers it.** The Sovereign server hands the question to Ollama on `127.0.0.1` (this computer only), and Qwen runs on your GPU.
3. **Your laptop → phone.** The answer streams back word by word over the same encrypted connection.

No OpenAI, Anthropic, Google or any other AI service is involved at any point. That is enforced, not just promised:

- **Outbound firewall** (`backend/egress.py`). Python code in the server process cannot connect, send or look up a name outside this computer and your private network, and it can start only Docker, Ollama, isolated tools and the apps you allow for desktop control. Each refusal is saved in `storage/audit.jsonl` with the time, process, destination and reason. The one exception is the **Model hub**, which only you (the host) can use to download model weights: it opens for at most 60 seconds at a time, and that is logged too.
- **Ollama is cut off by Windows Firewall** (`backend/ollama_guard.py`, Windows only for now). Sovereign runs its own copy of Ollama in `.sovereign/ollama`, on port 11500. Setup asks for administrator approval once, to add outbound block rules for that copy. Before every start the copy tries to reach the internet, and it is not started unless Windows refuses. Models are downloaded by a second, temporary Ollama that never sees a chat. The Ollama you use elsewhere does not change. To remove the rules, run `Remove-NetFirewallRule -Group 'Sovereign AI'` in an administrator PowerShell.
- **What it does not cover yet:** compiled libraries inside the server that open their own connections, Docker itself, name lookups by Ollama (Windows makes those for it), and Ollama on Linux and macOS. [docs/THREAT_MODEL.md](THREAT_MODEL.md) lists every known gap.
- **Telemetry switched off** for ChromaDB, Hugging Face and LangChain as well, in case the firewall is ever disabled.
- **Ollama listens on this computer only** (`127.0.0.1`), so nobody on your Wi-Fi can use your GPU directly.
- Everyone can tap **🔒 Private: answered on the host's laptop** in the chat to see the models in use, "Cloud AI services used: none", and the number of blocked outbound attempts (`GET /privacy`, after signing in).

Keep the Sovereign folder **out of OneDrive, Dropbox or Google Drive**. Chats are stored in that folder, and a sync app would upload them. On Windows, the launcher spots OneDrive and offers to move itself to `C:\Sovereign`.
