<p align="center">
  <img src="web/brand/logo.svg" alt="Cut it by Ai With Atif" width="360">
</p>

# Cut it by Ai With Atif

Turn long videos and live streams into captioned vertical clips, ready to post. Free and open source: run it on
your own computer or server, with your own AI key.

Paste a YouTube, Twitch or Kick link (or upload a file) and Cut it by Ai With Atif finds the moments worth clipping, cuts them to
9:16, adds word-by-word captions and a hook, and can post them to your connected accounts. It can also record a
creator's live stream and clip the highlights while the stream is still running (including real-time YouTube chat spike detection).

## What it does

- **Clips from any video.** Transcribes the audio, asks an AI which moments would hold a stranger's attention, and renders each one with captions in customizable font and animation styles.
- **11 Video Layouts & Multi-Aspect Ratio.** Render in `stack` (facecam top / game bottom), `bottom`, `circle` (circular facecam with real-time dynamic alpha mask), `side`, `blur`, `fill`, `game`, and 4 PiP corners (`pip_tl`, `pip_tr`, `pip_bl`, `pip_br`). Export in 9:16 vertical, 1:1 square, 4:5 portrait, 16:9 landscape, or 3:4.
- **Gaming Shout & Excitement Scoring.** Real-time detection of high-energy streamer moments in Hindi, Hinglish, and English (*"let's go"*, *"bhaago"*, *"arre yaar"*, *"goli"*, *"dhamaka"*, *"insane"*, *"omg"*) blended with volume surges.
- **Curated Profiles & Focus Briefs.** Choose `balanced`, `action`, or `dialogue` curation profiles, or pass custom focus briefs with keyword inclusion and exclusion filters.
- **AI Facecam Auto-Detection.** Automatically locates streamer facecams using local YuNet ONNX neural detection, with skin-tone/edge quadrant fallback.
- **Subtitle Import & Export.** 1-click SRT and WebVTT downloads for every clip, plus custom subtitle track uploads with word-level timing interpolation.
- **Social Cards & Branding.** Social post cards (`x_light`, `x_dark`, `tiktok_hook`, `breaking_news`), watermark corner placement, outro ribbons, and saved caption branding presets.
- **Live clipping & Multi-Stream Studio.** Watch and record up to 6 live streams concurrently (YouTube, Twitch, Kick) into a rolling buffer. Automatically detects hype moments (Hindi/Hinglish/English gaming calls, chat surges, and loudness jumps), generates viral clips in real time, and auto-posts them directly to YouTube, Instagram, and TikTok with 1-click batch auto-posting.
- **Workspaces per creator.** Channels, clip settings, posting rules and an activity log for each creator you clip.
- **Posting.** Connect YouTube, Instagram and TikTok in one click, then queue or auto-post finished clips, with spacing and daily caps (see [DEPLOY.md](DEPLOY.md#connecting-youtube-instagram-and-tiktok) for the one-time setup).
- **Bounded autonomy (optional).** Owner-configured `dry_run`, `approval_required` or `bounded_auto` runs discover
  permitted campaigns, check versioned rules/rights, score and clip inside existing gates, store media in Google
  Drive with checksums, build a daily Excel report and keep versioned learning history. Unknown rules/rights, missing
  or expired accounts, caps or closed publish mode stop with a plain reason. PeakCut never creates accounts, fakes
  engagement or bypasses approvals. See [docs/implementation/BOUNDED_AUTONOMY_REPORT.md](docs/implementation/BOUNDED_AUTONOMY_REPORT.md).
- **No sign-in on your own computer.** It opens straight into the dashboard. On a shared server, switch accounts on (`PEAKCUT_ACCOUNTS=1`) for email or Google sign-in and an admin dashboard.
- **Your own AI.** Gemini, OpenAI, Grok, Groq, OpenRouter, Claude, a local model through Ollama, or anything that speaks the OpenAI chat format. No key at all also works: clips are then picked by loudness.

## 🚀 Quick Start & Installation Guide

### 1. Prerequisites

Before installing, make sure you have:
1. **Python 3.10 or newer** ([python.org](https://www.python.org/downloads/))
2. **FFmpeg** installed and accessible in your system PATH:
   - **Windows**: `winget install Gyan.FFmpeg` (or download from [gyan.dev](https://www.gyan.dev/ffmpeg/builds/))
   - **macOS**: `brew install ffmpeg`
   - **Linux (Ubuntu/Debian)**: `sudo apt update && sudo apt install -y ffmpeg`
3. *(Optional)* **Node.js 18+** if you want to use the Remotion React video animation suite.

---

### 2. Clone the Repository

Put Cut it by Ai With Atif in a short folder that stays put: `C:\peakcut` on Windows, `~/peakcut` on a Mac or Linux. Not inside a temporary folder or an AI assistant's workspace: those get cleaned up, and on Windows a folder that deep stops the speech model from loading (Windows can't open files whose full path is over 260 characters).

```bash
git clone https://github.com/atifshahzad7861122-lgtm/Cut-It-By-Ai-With-Atif.git
cd Cut-It-By-Ai-With-Atif
```

### 3. Setup Virtual Environment & Install Packages

#### On Windows:
```powershell
# 1. Create a virtual environment
python -m venv .venv

# 2. Activate the virtual environment
.venv\Scripts\activate

# 3. Install Python requirements
pip install -r requirements.txt

# 4. (Optional) Install Remotion dependencies for React video animations
npm install
```

#### On macOS / Linux:
```bash
# 1. Create a virtual environment
python3 -m venv .venv

# 2. Activate the virtual environment
source .venv/bin/activate

# 3. Install Python requirements
pip install -r requirements.txt

# 4. (Optional) Install Remotion dependencies for React video animations
npm install
```

---

### 4. Run the Tool

#### Option A: One-Click Start (Windows)
Simply double-click `start.bat` in the project root, or in PowerShell/CMD run:
```powershell
.\start.bat
```

#### Option B: Terminal Command (Any OS)
With your virtual environment activated:
```bash
python -m studio.server
```

> **Note**: On the very first launch, the local speech-to-text model (~480 MB) downloads automatically in the background.

---

### 5. Open the Web Dashboard

Open your browser and navigate to:
👉 **[http://localhost:8765](http://localhost:8765)** (or `http://127.0.0.1:8765`)

There is no sign-in required when running locally on your computer—it opens straight to the dashboard!

---

### 6. Connect Your AI Key

1. Inside the dashboard, go to **Settings → AI**.
2. Choose your provider (**Gemini**, **OpenAI**, **Claude**, **Grok**, **Groq**, **OpenRouter**, or **Ollama** for 100% offline local AI).
3. Paste your API key and click **Find models** to choose from your provider's live model list.
4. Click **Save and test**.

*(Even without an AI key, the engine will still generate clips by detecting speech density and stream volume surges).*

## Choose your AI

PeakCut needs a chat model that can return JSON. The easy way is in the dashboard: **Settings, AI**. Pick the
service, paste your key, press **Find models** to choose from the service's own list, then **Save and test**. The
key is kept in the data folder on your machine and is never shown again.

If you prefer a file (or run a server), the same three things can go in `.env`. What is saved in the dashboard wins:

```ini
PEAKCUT_AI_PROVIDER=gemini
PEAKCUT_AI_MODELS=gemini-2.5-flash
PEAKCUT_AI_KEY=your-key-here
```

| `PEAKCUT_AI_PROVIDER` | Service | Where to get a key |
|---|---|---|
| `gemini` | Google Gemini | https://aistudio.google.com/apikey |
| `openai` | OpenAI | https://platform.openai.com/api-keys |
| `xai` | Grok (xAI) | https://console.x.ai |
| `groq` | Groq | https://console.groq.com/keys |
| `openrouter` | OpenRouter (many models, one key) | https://openrouter.ai/keys |
| `anthropic` | Claude | https://console.anthropic.com |
| `ollama` | A model on your own machine, no key | https://ollama.com |
| `custom` | Any OpenAI-compatible address: also set `PEAKCUT_AI_BASE_URL` | |

- `PEAKCUT_AI_MODELS` is the model id exactly as the service names it. Model names change often, so check the
  service's current list. Several ids separated by commas are tried in order, which gives you a fallback.
- A fast, inexpensive model is the right choice. A one-hour video is read in about four requests.
- You pay the AI service directly for what you use. The **AI usage** page in the app shows how many requests and
  tokens each video took.
- Speech to text does not use the AI service. It runs on your own machine, so audio never leaves it.

### Videos in Arabic

PeakCut hears English by default. To clip videos in Arabic, add the Arabic speech model once in
**Settings → Speech models** (about 107 MB), or choose **Arabic** under Options when adding a video and PeakCut
offers to download it. Set a creator's language on their Setup page so their live recordings use it too.
It understands Modern Standard Arabic and everyday dialects, and the AI turns English words said in between
back into English. Captions on the clips are in English.

## Settings

Everything is set through environment variables, normally in a `.env` file next to this README.
[`.env.example`](.env.example) lists every setting with a short explanation. The ones that matter first:

| Setting | What it is for |
|---|---|
| `PEAKCUT_AI_PROVIDER`, `PEAKCUT_AI_MODELS`, `PEAKCUT_AI_KEY` | The AI that picks clips and writes titles (or set it in the dashboard) |
| `PEAKCUT_ACCOUNTS` | `1` makes everyone sign in. Use it on any server other people can reach |
| `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` | Optional: Sign in with Google, and connecting YouTube |
| `PEAKCUT_SMTP_*`, `PEAKCUT_MAIL_FROM` | Optional: confirmation and password emails |
| `PEAKCUT_DATA` | Where videos, clips and the database are kept (default `./data`) |

`.env`, the `secrets/` folder and all user data are ignored by git. Keep keys there, never in the code.

## Admins

This only matters with accounts switched on (`PEAKCUT_ACCOUNTS=1`); without them you are the owner and can do
everything. An account is an admin only when the database says so. No email address is special in the code and no web request
can change a role. Do it on the machine that runs PeakCut:

```bash
python -m studio.admin grant you@example.com
```

`revoke` and `list` work the same way. The admin dashboard is at `/admin` and answers "not found" to everyone else.

## How it is built

| Part | What it is |
|---|---|
| `studio/` | The server: FastAPI, the clip pipeline, live recording, accounts |
| `studio/ai.py` | The only file that talks to an AI service. Add a provider here |
| `web/` | The pages: landing, sign-in, the app, the admin dashboard (plain HTML, CSS and JavaScript, no build step) |
| `tests/` | Tests that run against a throwaway copy of the app |
| `deploy/`, `Dockerfile`, `docker-compose.yml` | One-server deployment with PostgreSQL and automatic HTTPS |

Video work is done with `ffmpeg` and `yt-dlp`. Speech is transcribed with `sherpa-onnx` and NVIDIA's Parakeet
model (English) and FastConformer Arabic model, both released by NVIDIA under the Creative Commons Attribution 4.0
licence (CC-BY-4.0). The Arabic model was converted for sherpa-onnx with `tools/export_arabic_model.py`.
Data is kept per user: accounts in the database (SQLite on your own computer, PostgreSQL on a server), videos and
clips in each user's own folder. [AGENTS.md](AGENTS.md) is a short map of the code for contributors and AI coding
assistants.

## Where your videos and clips are kept

Everything PeakCut keeps is in one folder: videos, clips, recordings, creators, settings and the speech model. By
default it is the `data` folder inside PeakCut. **Settings, Storage** shows the folder and how much room its drive
has, opens it in one click, and lets you move it to another drive: choose the new folder, and PeakCut moves
everything there the next time it starts. If the drive is nearly full, PeakCut says so and stops taking new videos
until there is room. (`PEAKCUT_DATA` in `.env` still works and takes priority.)

## Updating Your Existing Installation

If you already have a previous version installed, upgrading to include all NeonClipping layouts, excite scoring, subtitle export/import, and multi-stream capabilities is completely seamless. Your `.env`, AI keys, clips, and database are **never** touched or overwritten.

### Method 1: Git Pull (Standard Update)

1. Open a terminal or PowerShell in your `Cut-It-By-Ai-With-Atif` directory:
   ```powershell
   git pull origin main
   ```

2. Activate your virtual environment and install updated packages:
   ```powershell
   # Windows:
   .venv\Scripts\activate
   pip install -r requirements.txt

   # macOS / Linux:
   source .venv/bin/activate
   pip install -r requirements.txt
   ```
   *(Optional: to enable high-accuracy YuNet neural facecam detection, you can run `pip install opencv-python-headless`)*

3. Restart your server:
   ```powershell
   # Windows one-click start:
   .\start.bat

   # Or manual command:
   python -m studio.server
   ```

### Method 2: Docker Update

If you run Cut it by Ai With Atif via Docker:
```bash
git pull origin main
docker compose up -d --build
```

---

## Deploy

[DEPLOY.md](DEPLOY.md) walks through a single server with Docker: the app, PostgreSQL, and Caddy for HTTPS.

```bash
docker compose up -d --build
```

## How it behaves under load

- The page asks the server one small question every few seconds. When nothing has changed, the answer comes
  straight from memory.
- Each person's videos wait in their own line and the lines take turns, so one person cannot hold everyone up.
- The server measures its own processor, memory and disk every second. Extra videos and recordings start only
  while there is room, wait briefly when it is nearly full, and continue the moment it frees up.
- There are no limits on upload size, video length, recordings, creators or storage unless you set them in
  `.env`. Five videos can be sent at once. Request sizes are always capped, so junk can't fill the memory.

## Tests

```bash
python tests/run.py
```

This starts a copy of the app on a spare port with an empty temporary data folder, runs the permission, abuse and
queue tests against it, then removes it. It needs no keys and never touches real data.

## Security

- With sign-in off, PeakCut listens on this computer only (`127.0.0.1`), refuses changes sent by other websites,
  and only answers to its own address. Do not expose it to the internet that way: turn accounts on.
- Passwords are stored only as salted scrypt hashes. Sessions are random tokens stored hashed; cookies are HTTP-only.
- Every route works out who is asking from the session, never from the request, so users only reach their own data.
- Only known video sites are fetched, and text from videos is treated as data when it is shown to the AI.
- Found a problem? Please report it privately through the repository's security advisories instead of opening a
  public issue.

## Operating notes

- Run `python -m studio.server`; settings come from `.env` (example in `.env.example`). Tests: `python tests/run.py`.
- Bounded autonomy modes and allowlists live in `GET/PUT /api/autonomy/settings`; runs are owner-started in
  `POST /api/autonomy/runs`. Hermes and agent tokens get read-only autonomy/learning tools only.
- Keep `PEAKCUT_PUBLISH_MODE=blocked` (fail-closed default) until OAuth, private staging checks and backup/restore
  are verified. Daily reports are saved under the data folder `users/<id>/reports/` and synced to Google Drive when
  connected. See `docs/implementation/PRODUCTION_VERIFICATION_CHECKLIST.md` and
  `docs/implementation/BOUNDED_AUTONOMY_REPORT.md`.

## Using it responsibly

Clip videos you made, or have permission to use. You are responsible for the rights to what you download, clip and
post, and for following the terms of the sites you fetch from and post to.

## Licence

[MIT](LICENSE). Caption fonts in `studio/fonts/` (Anton, Archivo Black, Poppins) are under the SIL Open Font
License; the licence texts are in the same folder.
