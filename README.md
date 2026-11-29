# Voice Coach

An always-on English speaking coach that runs on your laptop. It listens while you practise alone, while you
talk with an AI voice partner, or while you talk to real people. It helps you in real time and over time.

- **Live**: one button (or <kbd>Space</kbd>) starts listening. You see a live transcript, a **Suggestions** panel
  (better phrasing, stronger words, what you could say next) and a **Mistakes** panel (each mistake with a short
  fix). While you are still mid-sentence, quick hints appear too.
- **Instant coach**: always listening while you talk, alone or with someone. About every two seconds it checks
  what you have said so far, and a clear mistake shows up in big letters (~~he go~~ → **he goes**) about 2–3 s
  after you said it, often before you finish the sentence, with an optional soft chime. Say the right form and the
  card turns green ("You fixed it"); the screen tracks your fix rate. A **Topic helper** next to it shows 5
  useful words for what you are talking about (type a topic, or it is detected from your speech) and 3 example
  sentences; words get a tick once you actually use them. Runs separately from Live (`app/instant/`,
  `/ws/instant`, `frontend/js/instant.js`); sessions are saved and feed My Focus Areas. Costs roughly
  $0.01–0.02 per minute of speaking, because each sentence is re-checked as it grows.
- **Practice**: pick a topic and talk with an AI partner who speaks back. A **Topic vocabulary** card shows 10
  useful words for the topic as the conversation starts (loaded as soon as you pick it), each with a meaning and a
  supporting example sentence; "10 more words" takes it to 20, and words you say get a tick. It keeps its replies short, naturally
  repeats your mistakes back in the correct form, and steers the talk towards your weak spots.
- **Summary** when you press Stop: your full transcript, a clean corrected paragraph ("what you should have
  said"), the key lessons, and every mistake (original, corrected, type, explanation).
- **My Focus Areas**: the pattern engine finds your recurring mistakes across all sessions, shows examples
  from your own speech and short drills, and tracks progress (mistakes per 100 words, fillers, speaking speed).
- **Only your voice is graded**: record a 20-second voice sample once (⚙ Settings). Other people in the room
  are shown greyed out and are not checked. This runs locally.

## Setup (Windows, macOS, Linux)

Needs Python 3.11+ and Chrome or Edge.

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows (PowerShell: .\.venv\Scripts\Activate.ps1)
# source .venv/bin/activate     # macOS / Linux
pip install -r requirements.txt
cp .env.example .env            # Windows: copy .env.example .env
```

Put your key in `.env` (`OPENROUTER_API_KEY=...` or `OPENAI_API_KEY=...`), then:

```bash
uvicorn app.main:app --port 8000
```

Open **http://localhost:8000**, press **Start listening**, and allow the microphone. Browsers only allow the mic
on `localhost` or HTTPS.

Tests (no key or network needed; every AI call is faked):

```bash
python -m pytest -q
```

## How it works

```
browser (frontend/)                                 server (app/)
  mic → voice-activity detection ── WAV per sentence ──►  /ws/session ─► audio/stt     (speech to text)
  browser recognition (instant partial words) ─ partial ─►               audio/speaker  (is it me?)
                                                                         analysis/live  (mistakes + suggestions)
  transcript · Suggestions · Mistakes  ◄────── JSON events ──────────    practice_agent (partner reply + voice)
                                                                         summary        (on Stop)
                                                                         patterns       (after sessions / on demand)
                                                                         storage        (SQLite via SQLAlchemy)
```

- **Live = one sentence at a time.** The browser cuts audio at each pause (adjusts to room noise) and sends
  that sentence over the WebSocket. The server transcribes it (about 1 s) and runs one structured-JSON analysis
  for both panels, so it stays fast and cheap. Silence is never sent.
- **Two transcripts.** The words you see while you talk come from the browser's own recognizer (instant, free).
  The text that is stored and graded comes from the speech-to-text model, because browser recognition quietly
  fixes grammar and would hide your mistakes.
- **Streaming STT.** The configured models are request/response per sentence. A true streaming provider can be
  added by implementing `STTProvider` in `app/audio/stt.py`; nothing else changes.
- **Safety nets.** A chat model used for speech to text sometimes answers you instead of transcribing; such
  replies are detected and rejected. A transcript in the wrong alphabet (a model that translated) is retried.
  Known "phantom" phrases from silence ("Thank you.") are dropped.

## Modules

| Module | Responsibility |
|---|---|
| `app/audio/stt.py` | swappable speech-to-text providers, fallback chain, guards |
| `app/audio/speaker.py` | local voice match (sherpa-onnx, WeSpeaker CAM++ model, about 28 MB, downloaded on first use) |
| `app/analysis/` | per-sentence mistakes + suggestions (strict JSON schema), live hints, output validation |
| `app/summary/` | end-of-session corrected paragraph and key points |
| `app/patterns/` | pattern engine (aggregate → LLM → Focus Areas + drills + agent hints), progress numbers |
| `app/practice_agent/` | AI conversation partner (speaks with its own voice), topics, text to speech + cache |
| `app/storage/` | SQLAlchemy models (sessions, utterances, mistakes, focus areas, drills, voice profile) |
| `app/api/` | WebSocket session protocol (`ws.py`, documented at the top) and REST routes |
| `frontend/` | plain HTML + ES-module JavaScript, no build step |

## Models (defaults, all configurable in `.env`)

| Job | Default (OpenRouter) | Why |
|---|---|---|
| Speech to text | `openai/gpt-4o-mini-transcribe` → `openai/gpt-audio-mini` | keeps your mistakes and fillers word for word, about 0.9 s |
| Mistakes + suggestions, summary, patterns | `openai/gpt-5-mini` (low reasoning effort) | reliable structured JSON |
| Hints while you speak | `google/gemini-2.5-flash-lite` | about 0.7 s |
| Instant coach checker (`INSTANT_CHECK_MODEL`) | `google/gemini-3.1-flash-lite` | caught 7/7 test mistakes, about 1.3 s after transcription |
| Practice partner | `openai/gpt-audio-mini` (voice "alloy") | one call returns the reply already spoken |
| Speaker buttons | `openai/gpt-audio-mini` → `fish-audio/s2-pro` → browser voice | clips are cached in `data/tts_cache` |

Data lives in `data/voice_coach.db` (SQLite). Nothing is uploaded except the audio and text sent to the AI
provider you configured.

## Cost

Each sentence costs one transcription and one analysis call; hints add a few tiny calls while you speak (turn
off with `HINT_MODEL=`). Practice adds one voice reply per turn. The pattern engine runs at most about once a
day automatically, or when you press **Analyse my history**.

## Deploy to Azure (free tier, owner-only)

Live at **https://app-voicecoach.azurewebsites.net**, for one person only. Design:
`docs/superpowers/specs/2026-11-29-azure-deploy-design.md`.

| What | Where |
|---|---|
| Subscription | `Voicagent_subscription` (its own bill, so usage is easy to see) |
| Resources | `rg-voicecoach`, `asp-voicecoach` (App Service plan, **F1 Free**, Linux, West US 2), `app-voicecoach` (Python 3.13) |
| Sign-in | App Service Authentication with Microsoft sign-in, app registration `appreg-voicecoach-web` with "assignment required"; only the owner is assigned. The app also checks the signed-in email (`ALLOWED_EMAILS`). |
| Deploys | `.github/workflows/deploy.yml`: on every push to `main` (not docs-only), runs the tests, deploys, then checks the sign-in lock is on. GitHub signs in with OIDC through `appreg-voicecoach-github`, which may only update this web app. No secrets in GitHub. |
| Cost | $0 on F1; budget `budget-voicecoach` emails at 50 % and 100 % of $1/month. |

**One-time setup** (already done; re-running is safe and only fixes drift). Sign in with `az login` and
`gh auth login`, then from the repo root:

```powershell
powershell -ExecutionPolicy Bypass -File infra\setup.ps1
```

It creates everything above, copies `OPENROUTER_API_KEY` from your local `.env` into the app's Azure settings
(never into git or GitHub) and sets the GitHub repo variables `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`,
`AZURE_SUBSCRIPTION_ID`, `AZURE_WEBAPP_NAME`.

**Free-tier limits:** 60 CPU-minutes a day (the app pauses until the next day if exceeded), 1 GB storage, and it
sleeps after about 20 idle minutes, so the first page load can take up to a minute. If that gets in the way,
switch the plan to Basic B1 (about $13/month) in `infra/main.bicep` and re-run the setup. Data lives in
`/home/data` on Azure and survives restarts and deploys; SQLite uses `SQLITE_JOURNAL_MODE=DELETE` there because
that storage is a network share.

**Copying local history up (once, already done):** `powershell -ExecutionPolicy Bypass -File infra\copy-data.ps1`
makes a clean copy of `data\voice_coach.db`, stops the app, uploads it to `/home/data`, starts the app and checks
the session count. It refuses to overwrite a cloud database that already has sessions unless you add `-Force`, so
running it again can't wipe history that only exists in the cloud.
