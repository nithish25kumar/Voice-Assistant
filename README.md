# Clinic Receptionist (Voice + Web UI)

Books, reschedules, and cancels clinic appointments by **voice** (LiveKit Agents + Sarvam AI in **English & Tamil**) or through a **web portal**, backed by SQLite (`clinic.db`) and JSONL call logging (`calls.jsonl`).

**Live demo:** https://polite-phoenix-5cfca5.netlify.app. Anyone can open the staff pages there, so use made-up names and phone numbers. The first load can be slow while the backend wakes up.

## Measured Results

Tested on 23 December 2026 with the scripts in `evals/` (see [Measure Speed and Booking Success](#6-measure-speed-and-booking-success)).

| Measure | Before tuning | Now |
| --- | --- | --- |
| Time until the caller hears the first sound of a reply | 2 to 2.5 s | about 0.52 s |
| Simulated callers who ended with the right booking | not measured | 19 of 20 (95%) |

- The first sound is usually a short "Okay." The answer typically follows after another 0.05 to 0.2 s.
- After asking for a phone number, the agent waits about 1 s on purpose so it does not cut in between digits.
- Timing came from three computer-generated spoken calls on a Mac, two in English and one in Tamil. Real phone lines add delay.
- The 20 callers were typed conversations, so they do not include speech recognition mistakes. Real callers may score lower.

## Features

- **Voice receptionist (`agent.py`)** — LiveKit Agents with Silero VAD, turn detection, `google/gemini-2.5-flash-lite` with `openai/gpt-4.1-mini` as backup (via LiveKit inference; set `LLM_MODEL` to change it), and Sarvam speech.
- **Natural pacing (`conversation_features.py`)** — A pre-recorded "Okay." covers thinking time, a silent caller is asked twice before the call ends, the agent waits longer while a phone number is dictated, and each reply's delay is logged to `latency.jsonl`.
- **Bilingual support (`language_features.py`)** — Switch between **English** (`en-IN`) and **Tamil** (`ta-IN`) mid-call or in the web UI.
- **Safety & handoff (`receptionist_features.py`)** — Fixed regex emergency escalation (default `112`), warm SIP staff transfer (`WarmTransferTask`), and structured event logging to `calls.jsonl`.
- **Clinic rules (`db.py`)** — SQLite storage in IST (`Asia/Kolkata`):
  - **Dr. Priya** — general physician
  - **Dr. Arun** — dentist
  - Hours: **Monday–Saturday, 10:00–13:00 and 16:00–19:00 IST** (30-minute slots, closed Sundays)
  - Prevents double-booking and validates 10-digit phone numbers on every change
- **Web Portal (`web_server.py` + `web/`)** — Built with `aiohttp` (no extra build step):
  - **Talk** — Voice call to `agent.py dev` with live captions, a waveform driven by the real audio, and a listening/thinking/speaking state. Typed chat (works without LiveKit) and each doctor's next free times sit beside it.
  - **Book** — Doctor, day, time and patient on one page, with the details read back before saving.
  - **My visits** — Look up upcoming visits by phone number, move, or cancel.
  - **Schedule** (staff) — Appointments grouped by day, with today's totals, doctor filters, search, phone masking, and move/cancel.
  - **Activity** (staff) — Event breakdown from `calls.jsonl`, emergency check tester, and a filterable recent log.

## Project Structure

```text
.
├── agent.py                  # LiveKit voice receptionist worker
├── db.py                     # SQLite booking store & clinic rules (IST)
├── conversation_features.py  # Acknowledgements, silent callers, latency log
├── evals/                    # Spoken-call latency test & simulated-caller booking test
├── language_features.py      # English / Tamil Sarvam STT & TTS mixin
├── receptionist_features.py  # Emergency filter, SIP warm transfer & event log
├── web_server.py             # aiohttp API server & static host for the web UI
├── web/
│   ├── index.html            # Single-page portal markup
│   ├── styles.css            # Responsive clinical theme
│   └── app.js                # UI logic, chat, booking & LiveKit client
├── test_db.py                # Booking rule tests
├── test_conversation.py      # Pacing, silent-caller and phone-number tests
├── clinic_shared.py          # Constants and logging shared by the agent and web server
├── Dockerfile, start.sh      # One container running the web server and voice agent
├── render.yaml               # Render backend service
├── netlify.toml              # Netlify front end and proxy to Render
└── requirements.txt          # Python dependencies
```

## Setup

1. Create a virtual environment and install dependencies:

   ```bash
   python -m venv venv
   source venv/bin/activate        # Windows: venv\Scripts\activate
   pip install -r requirements.txt
   ```

2. Create a `.env` file in the project root with your keys:

   ```env
   # Required for LiveKit voice calls
   LIVEKIT_URL=wss://your-project.livekit.cloud
   LIVEKIT_API_KEY=your_livekit_api_key
   LIVEKIT_API_SECRET=your_livekit_api_secret

   # Required for Sarvam AI English/Tamil speech
   SARVAM_API_KEY=your_sarvam_api_key

   # Optional: staff warm transfer & overrides
   SIP_OUTBOUND_TRUNK_ID=
   STAFF_PHONE_NUMBER=
   EMERGENCY_NUMBER=112
   CALL_LOG=calls.jsonl
   WEB_HOST=127.0.0.1
   WEB_PORT=8080
   ```

## Run

### 1. Website UI
```bash
python web_server.py
```
Open **http://127.0.0.1:8080** in your browser. Instant Chat, booking, lookups, staff schedule, and call analytics work immediately against `clinic.db` and `calls.jsonl`.

### 2. Live Voice Calls (Website or Playground)
In a second terminal, start the LiveKit worker:
```bash
python agent.py dev
```
Then click **Start call** on the Talk page (or test in LiveKit Agents Playground).

### 3. Local Mic Console Mode
```bash
python agent.py console
```
Try saying: *"I want to see the dentist on Monday morning."* or *"Tamil"*.

### 4. Call Log Summary (CLI)
```bash
python receptionist_features.py
```

### 5. Run Tests
```bash
pytest
```

### 6. Measure Speed and Booking Success
These use a little LiveKit and Sarvam credit. They never touch `clinic.db`.
```bash
python evals/voice_latency.py --lines   # speaks a whole booking call and times each reply
python evals/booking_eval.py --show     # 20 simulated callers, checked against the database
```

## Deployment

The live demo has two parts:

- **Render** runs the `Dockerfile` as one web service: `start.sh` starts the web server and, when the LiveKit keys are set, the voice agent. `render.yaml` describes the service. Set `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET` and `SARVAM_API_KEY` in the Render dashboard.
- **Netlify** serves the `web/` folder. `netlify.toml` forwards `/api/*` to the Render address, so change that address if you deploy your own copy.

To run the same container yourself:

```bash
docker build -t clinic-receptionist .
docker run --env-file .env -e WEB_HOST=0.0.0.0 -p 8080:8080 clinic-receptionist
```

To keep bookings when the container is replaced, attach a persistent disk and point `DB_PATH` and `CALL_LOG` at it. `render.yaml` has a commented example for a disk mounted at `/data`.

## API Endpoints (`web_server.py`)

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/health` | Server health & current IST time |
| `GET` | `/api/config` | Doctors, clinic hours, languages, emergency number & integration status |
| `GET` | `/api/slots?doctor=...&day=YYYY-MM-DD` | Live slot availability (free / booked / past / closed) |
| `POST` | `/api/appointments` | Book an appointment into `clinic.db` |
| `GET` | `/api/appointments/find?phone=...` | Find upcoming appointments for a 10-digit phone number |
| `GET` | `/api/appointments/schedule` | List schedule (`day`, `doctor`, `upcoming` query params) |
| `PATCH` | `/api/appointments/{id}/reschedule` | Move an existing appointment (requires matching phone) |
| `DELETE` | `/api/appointments/{id}?phone=...` | Cancel an appointment (requires matching phone) |
| `POST` | `/api/chat` | Stateful bilingual receptionist chat (uses `db.Clinic` & `EMERGENCY`) |
| `POST` | `/api/emergency-check` | Test text against the `EMERGENCY` regex |
| `GET` | `/api/analytics` | Call & event summary from `calls.jsonl` + appointment counts |
| `POST` | `/api/livekit/token` | Mint a short-lived LiveKit room token for browser voice calls |

## Limits

- There is no staff login. Anyone who can open the site can see the schedule, including patient names and phone numbers, and move or cancel visits.
- Without a persistent disk, bookings and call logs on Render are lost whenever the service restarts or redeploys.
- Warm SIP staff transfer requires `SIP_OUTBOUND_TRUNK_ID` and `STAFF_PHONE_NUMBER` in `.env`.
- The emergency keyword filter in `receptionist_features.py` currently matches English phrases only.
- In voice mode, confirmation before booking relies on the system prompt (the web UI and instant chat enforce explicit confirmation).
- Anyone who knows a phone number can modify its appointments (no OTP verification).
- Demo project: use made-up caller details.
