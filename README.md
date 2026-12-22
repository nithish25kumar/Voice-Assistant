# Clinic Receptionist (Voice + Web UI)

Books, reschedules, and cancels clinic appointments by **voice** (LiveKit Agents + Sarvam AI in **English & Tamil**) or through a **web portal**, backed by SQLite (`clinic.db`) and JSONL call logging (`calls.jsonl`).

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
  - **Reception Desk** — Live IST open/closed status, KPIs, **Live Voice Call** (connects directly to `agent.py dev`), and **Instant Receptionist Chat** (works even without LiveKit running, with read-back confirmation, English/தமிழ் switching, and emergency detection).
  - **Book Appointment** — Doctor selection, live Morning/Evening slot grid, and digit-by-digit phone read-back confirmation before saving.
  - **My Appointments** — Look up upcoming visits by phone number, reschedule, or cancel.
  - **Staff Schedule** — View upcoming, single-day, or all appointments with doctor filters, search, phone masking toggle, and inline move/cancel actions.
  - **Calls & Safety** — Event breakdown from `calls.jsonl`, emergency regex tester, integration readiness status, and filterable recent log.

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
└── requirements.txt          # Python dependencies
```

## Setup

1. Create a virtual environment and install dependencies:

   ```bash
   python -m venv venv
   source venv/bin/activate        # Windows: venv\Scripts\activate
   pip install -r requirements.txt
   pip install livekit-plugins-sarvam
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
Then click **Start Voice Call** on the Reception Desk page (or test in LiveKit Agents Playground).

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

- Warm SIP staff transfer requires `SIP_OUTBOUND_TRUNK_ID` and `STAFF_PHONE_NUMBER` in `.env`.
- The emergency keyword filter in `receptionist_features.py` currently matches English phrases only.
- In voice mode, confirmation before booking relies on the system prompt (the web UI and instant chat enforce explicit confirmation).
- Anyone who knows a phone number can modify its appointments (no OTP verification).
- Demo project: use made-up caller details.
