"""Web UI server for the Clinic Receptionist project.

Integrates directly with:
- db.py (Clinic, DOCTORS, TIMES, IST, clean_phone, now)
- receptionist_features.py (EMERGENCY, EMERGENCY_NUMBER, LOG_FILE, log_event)
- language_features.py (LANGUAGES)
- agent.py (LiveKit room token generation for live voice calls)

Run:
    ./venv/bin/python web_server.py
"""
from __future__ import annotations

import json
import os
import re
import uuid
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from aiohttp import web
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

from livekit import api as livekit_api

from db import DOCTORS, IST, TIMES, Clinic, clean_phone, now
from clinic_shared import EMERGENCY, EMERGENCY_NUMBER, LANGUAGES, LOG_FILE, log_event

WEB_DIR = BASE_DIR / "web"
DB_PATH = os.getenv("DB_PATH", str(BASE_DIR / "clinic.db"))
LOG_PATH = Path(LOG_FILE) if Path(LOG_FILE).is_absolute() else BASE_DIR / LOG_FILE

CLINIC_HOURS_TEXT = "Monday to Saturday, 10:00–13:00 and 16:00–19:00 IST"
MORNING_SLOTS = [t for t in TIMES if int(t.split(":")[0]) < 13]
EVENING_SLOTS = [t for t in TIMES if int(t.split(":")[0]) >= 16]


def clinic_is_open(dt: datetime | None = None) -> tuple[bool, str]:
    dt = dt or now()
    if dt.weekday() == 6:
        return False, "Closed (Sunday)"
    minutes = dt.hour * 60 + dt.minute
    if 10 * 60 <= minutes < 13 * 60:
        return True, "Open Now"
    if 16 * 60 <= minutes < 19 * 60:
        return True, "Open Now"
    return False, "Closed"


def get_day_slots(clinic: Clinic, doctor: str, day: str) -> dict[str, Any]:
    if doctor not in DOCTORS:
        raise ValueError(f"Unknown doctor. Choose from: {', '.join(DOCTORS)}")
    d = date.fromisoformat(day)
    if d.weekday() == 6:
        return {
            "doctor": doctor,
            "specialty": DOCTORS[doctor],
            "day": day,
            "closed": True,
            "closed_reason": "Closed on Sundays",
            "free_slots": [],
            "slots": [],
        }
    taken = {
        r[0].split(" ", 1)[1]
        for r in clinic.con.execute(
            "SELECT start FROM appt WHERE doctor=? AND start LIKE ?", (doctor, day + "%")
        )
    }
    current = now()
    slots = []
    free = []
    for t in TIMES:
        slot_dt = datetime.fromisoformat(f"{day} {t}")
        if t in taken:
            status = "booked"
        elif slot_dt <= current:
            status = "past"
        else:
            status = "free"
            free.append(t)
        slots.append(
            {
                "time": t,
                "session": "morning" if int(t.split(":")[0]) < 13 else "evening",
                "status": status,
            }
        )
    return {
        "doctor": doctor,
        "specialty": DOCTORS[doctor],
        "day": day,
        "closed": False,
        "closed_reason": None,
        "free_slots": free,
        "slots": slots,
    }


def list_schedule(
    clinic: Clinic,
    day: str | None = None,
    doctor: str | None = None,
    upcoming_only: bool = False,
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if day:
        date.fromisoformat(day)
        clauses.append("start LIKE ?")
        params.append(day + "%")
    elif upcoming_only:
        clauses.append("start > ?")
        params.append(now().strftime("%Y-%m-%d %H:%M"))
    if doctor and doctor in DOCTORS:
        clauses.append("doctor = ?")
        params.append(doctor)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = clinic.con.execute(
        f"SELECT id, doctor, start, name, phone FROM appt {where} ORDER BY start ASC",
        params,
    ).fetchall()
    result = []
    current_str = now().strftime("%Y-%m-%d %H:%M")
    for appt_id, doc, start, name, phone in rows:
        d_part, t_part = start.split(" ", 1)
        result.append(
            {
                "id": appt_id,
                "doctor": doc,
                "specialty": DOCTORS.get(doc, ""),
                "start": start,
                "day": d_part,
                "time": t_part,
                "name": name,
                "phone": phone,
                "phone_masked": f"******{phone[-4:]}" if len(phone) >= 4 else phone,
                "is_upcoming": start > current_str,
            }
        )
    return result


def read_analytics(clinic: Clinic) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    if LOG_PATH.exists():
        with LOG_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

    counts = Counter(r.get("event", "unknown") for r in rows)
    total_calls = len({r.get("call", "unknown") for r in rows})
    recent = []
    for r in reversed(rows[-40:]):
        ts = r.get("ts")
        ts_ist = ""
        if isinstance(ts, (int, float)):
            ts_ist = datetime.fromtimestamp(ts, tz=IST).strftime("%Y-%m-%d %H:%M:%S")
        recent.append(
            {
                "call": r.get("call", "unknown"),
                "event": r.get("event", "unknown"),
                "ts": ts,
                "ts_ist": ts_ist,
            }
        )

    today = now().strftime("%Y-%m-%d")
    today_appts = list_schedule(clinic, day=today)
    upcoming_appts = list_schedule(clinic, upcoming_only=True)
    free_today = 0
    for doc in DOCTORS:
        free_today += len(clinic.free_slots(doc, today))

    return {
        "total_calls": total_calls,
        "total_events": len(rows),
        "events": dict(counts.most_common()),
        "recent": recent,
        "today_appointments": len(today_appts),
        "upcoming_appointments": len(upcoming_appts),
        "free_slots_today": free_today,
        "total_slots_today": len(DOCTORS) * len(TIMES) if now().weekday() != 6 else 0,
        "log_file": LOG_PATH.name,
    }


def json_error(message: str, status: int = 400) -> web.Response:
    return web.json_response({"error": message}, status=status)


def format_phone_digits(phone: str) -> str:
    return " ".join(phone)


# ---------------------------------------------------------------------------
# Stateful in-browser receptionist chat engine (uses db.py & project rules)
# ---------------------------------------------------------------------------

WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "திங்கள்": 0,
    "tuesday": 1,
    "tue": 1,
    "செவ்வாய்": 1,
    "wednesday": 2,
    "wed": 2,
    "புதன்": 2,
    "thursday": 3,
    "thu": 3,
    "வியாழன்": 3,
    "friday": 4,
    "fri": 4,
    "வெள்ளி": 4,
    "saturday": 5,
    "sat": 5,
    "சனி": 5,
    "sunday": 6,
    "sun": 6,
    "ஞாயிறு": 6,
}


def parse_doctor(text: str) -> str | None:
    low = text.lower()
    if any(k in low for k in ("arun", "dentist", "dental", "tooth", "teeth", "அருண்", "பல்")):
        return "Dr. Arun"
    if any(
        k in low
        for k in ("priya", "general", "physician", "fever", "cold", "checkup", "பிரியா", "பொது")
    ):
        return "Dr. Priya"
    return None


def parse_day(text: str) -> str | None:
    low = text.lower()
    m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", low)
    if m:
        try:
            date.fromisoformat(m.group(1))
            return m.group(1)
        except ValueError:
            return None
    today = now().date()
    if any(k in low for k in ("today", "இன்று")):
        return str(today)
    if any(k in low for k in ("tomorrow", "நாளை")):
        return str(today + timedelta(days=1))
    for word, target_wd in WEEKDAYS.items():
        if re.search(rf"\b{re.escape(word)}\b", low) or (
            not word.isascii() and word in low
        ):
            delta = (target_wd - today.weekday()) % 7
            if delta == 0 and "next" in low:
                delta = 7
            return str(today + timedelta(days=delta))
    return None


def parse_time(text: str) -> str | None:
    low = text.lower().strip()
    m = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", low)
    if m:
        h, mn = int(m.group(1)), int(m.group(2))
        return f"{h:02d}:{mn:02d}"
    m = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", low)
    if m:
        h = int(m.group(1))
        mn = int(m.group(2) or 0)
        ampm = m.group(3)
        if ampm == "pm" and h < 12:
            h += 12
        if ampm == "am" and h == 12:
            h = 0
        return f"{h:02d}:{mn:02d}"
    return None


def parse_phone(text: str) -> str | None:
    # Look for a sequence containing at least 10 digits
    candidates = re.findall(r"(?:\+?91[\s-]?)?(?:\d[\s-]?){10,12}", text)
    for c in candidates:
        digits = "".join(ch for ch in c if ch.isdigit())
        if len(digits) >= 10:
            return digits[-10:]
    return None


def is_yes(text: str) -> bool:
    low = text.strip().lower()
    return any(
        re.search(rf"\b{w}\b", low)
        for w in ("yes", "yeah", "yep", "confirm", "confirmed", "ok", "okay", "sure", "book it", "go ahead")
    ) or any(w in low for w in ("ஆம்", "சரி", "உறுதி"))


def is_no(text: str) -> bool:
    low = text.strip().lower()
    return any(
        re.search(rf"\b{w}\b", low)
        for w in ("no", "nope", "cancel it", "don't", "do not", "stop", "never mind")
    ) or any(w in low for w in ("இல்லை", "வேண்டாம்"))


class ChatSessionManager:
    def __init__(self, clinic: Clinic):
        self.clinic = clinic
        self.sessions: dict[str, dict[str, Any]] = {}

    def _get(self, session_id: str) -> dict[str, Any]:
        if session_id not in self.sessions:
            self.sessions[session_id] = {
                "language": "english",
                "intent": None,
                "draft": {},
                "pending": None,
                "awaiting": None,
            }
        return self.sessions[session_id]

    def _t(self, lang: str, en: str, ta: str) -> str:
        return ta if lang == "tamil" else en

    def handle(self, session_id: str, message: str, explicit_lang: str | None = None) -> dict[str, Any]:
        state = self._get(session_id)
        if explicit_lang and explicit_lang.lower() in LANGUAGES:
            state["language"] = explicit_lang.lower()

        text = (message or "").strip()
        if not text:
            return {"reply": self._t(state["language"], "How can I help you today?", "இன்று நான் உங்களுக்கு எப்படி உதவட்டும்?"), "language": state["language"]}

        low = text.lower()
        call_id = f"webchat-{session_id[:12]}"

        # 1. Fixed emergency rule (mirrors SafetyHandoffAgent.on_user_turn_completed)
        if EMERGENCY.search(text):
            log_event(call_id, "emergency")
            msg = self._t(
                state["language"],
                f"This may be an emergency. Please call {EMERGENCY_NUMBER} now or go to the nearest emergency department immediately.",
                f"இது அவசர நிலையாக இருக்கலாம். உடனடியாக {EMERGENCY_NUMBER} என்ற எண்ணை அழைக்கவும் அல்லது அருகிலுள்ள அவசர சிகிச்சை பிரிவுக்குச் செல்லவும்.",
            )
            return {
                "reply": msg,
                "language": state["language"],
                "emergency": True,
                "emergency_number": EMERGENCY_NUMBER,
                "event": "emergency",
            }

        # 2. Language switch (mirrors LanguageMixin.set_language)
        wants_tamil = any(k in low for k in ("tamil", "tamizh", "தமிழ்"))
        wants_english = any(k in low for k in ("english", "ஆங்கிலம்"))
        if wants_tamil and not any(k in low for k in ("book", "find", "cancel", "reschedule")):
            state["language"] = "tamil"
            return {
                "reply": "சரி, இனி தமிழில் தொடரலாம். முன்பதிவு செய்ய, நேரத்தை மாற்ற, அல்லது ரத்து செய்ய விரும்புகிறீர்களா?",
                "language": "tamil",
            }
        if wants_english and not any(k in low for k in ("book", "find", "cancel", "reschedule")):
            state["language"] = "english"
            return {
                "reply": "Sure, we will continue in English. Would you like to book, reschedule, or find an appointment?",
                "language": "english",
            }

        lang = state["language"]

        # 3. Reset
        if low in ("reset", "start over", "clear", "new"):
            self.sessions[session_id] = {
                "language": lang,
                "intent": None,
                "draft": {},
                "pending": None,
                "awaiting": None,
            }
            return {
                "reply": self._t(
                    lang,
                    "Cleared. How can I help you with an appointment?",
                    "புதிதாகத் தொடங்கலாம். முன்பதிவில் நான் எப்படி உதவட்டும்?",
                ),
                "language": lang,
            }

        # 4. Staff handoff (mirrors SafetyHandoffAgent.transfer_to_staff)
        if any(
            k in low
            for k in ("transfer", "human", "real person", "speak to staff", "talk to staff", "operator", "நபர்", "ஊழியர்")
        ):
            log_event(call_id, "handoff_requested")
            sip_ready = bool(os.getenv("STAFF_PHONE_NUMBER") and os.getenv("SIP_OUTBOUND_TRUNK_ID"))
            if not sip_ready:
                log_event(call_id, "handoff_failed")
                return {
                    "reply": self._t(
                        lang,
                        "I've noted your request to speak with our clinic staff. Phone transfer is temporarily unavailable—please try again later or book directly here.",
                        "ஊழியருடன் பேசுவதற்கான கோரிக்கை பதிவு செய்யப்பட்டது. ஆனால் தொலைபேசி மாற்றம் இன்னும் அமைக்கப்படவில்லை. தயவுசெய்து பின்னர் முயற்சிக்கவும்.",
                    ),
                    "language": lang,
                    "handoff": "unavailable",
                    "event": "handoff_failed",
                }
            return {
                "reply": self._t(
                    lang,
                    "I have logged your transfer request. Clinic staff will connect with you shortly.",
                    "உங்கள் அழைப்பு மாற்றக் கோரிக்கை பதிவு செய்யப்பட்டது. எங்கள் ஊழியர் விரைவில் இணைவார்.",
                ),
                "language": lang,
                "handoff": "requested",
                "event": "handoff_requested",
            }

        # 5. Handle pending confirmation (read-back rule from agent.py!)
        if state["pending"]:
            pending = state["pending"]
            if is_yes(text):
                try:
                    if pending["type"] == "book":
                        appt_id = self.clinic.book(
                            pending["doctor"],
                            pending["day"],
                            pending["time"],
                            pending["name"],
                            pending["phone"],
                        )
                        log_event(call_id, "booked")
                        state["pending"] = None
                        state["intent"] = None
                        state["draft"] = {}
                        state["awaiting"] = None
                        return {
                            "reply": self._t(
                                lang,
                                f"Booked! Your appointment ID is #{appt_id} with {pending['doctor']} on {pending['day']} at {pending['time']}.",
                                f"முன்பதிவு முடிந்தது! உங்கள் எண் #{appt_id}. {pending['doctor']}, {pending['day']} அன்று {pending['time']} மணி.",
                            ),
                            "language": lang,
                            "action_result": {**pending, "type": "booked", "id": appt_id},
                            "event": "booked",
                        }
                    if pending["type"] == "cancel":
                        self.clinic.cancel(pending["id"], pending["phone"])
                        log_event(call_id, "cancelled")
                        state["pending"] = None
                        return {
                            "reply": self._t(
                                lang,
                                f"Appointment #{pending['id']} has been cancelled.",
                                f"முன்பதிவு #{pending['id']} ரத்து செய்யப்பட்டது.",
                            ),
                            "language": lang,
                            "action_result": {"type": "cancelled", "id": pending["id"]},
                            "event": "cancelled",
                        }
                except ValueError as e:
                    state["pending"] = None
                    return {"reply": str(e), "language": lang}
            elif is_no(text):
                state["pending"] = None
                state["awaiting"] = None
                return {
                    "reply": self._t(
                        lang,
                        "No problem, I did not make any changes. How else can I help?",
                        "சரி, எந்த மாற்றமும் செய்யவில்லை. வேறு ஏதேனும் உதவி தேவையா?",
                    ),
                    "language": lang,
                }
            else:
                return {
                    "reply": self._t(
                        lang,
                        "Please reply Yes to confirm or No to cancel this request.",
                        "தயவுசெய்து உறுதிப்படுத்த ஆம் (Yes) அல்லது வேண்டாம் (No) என பதிலளிக்கவும்.",
                    ),
                    "language": lang,
                    "pending": pending,
                }

        # 6. Handle direct awaiting phone for lookup
        phone = parse_phone(text)
        doctor = parse_doctor(text)
        day = parse_day(text)
        slot_time = parse_time(text)

        if state["awaiting"] == "find_phone" or (
            any(k in low for k in ("find", "my appointment", "my booking", "lookup", "check appointment", "என் முன்பதிவு", "கண்டுபிடி"))
            and state["intent"] != "book"
        ):
            if not phone:
                state["intent"] = "find"
                state["awaiting"] = "find_phone"
                return {
                    "reply": self._t(
                        lang,
                        "Please share your 10-digit phone number so I can look up your upcoming appointments.",
                        "உங்கள் வரவிருக்கும் முன்பதிவுகளைப் பார்க்க 10 இலக்க தொலைபேசி எண்ணைச் சொல்லவும்.",
                    ),
                    "language": lang,
                }
            state["awaiting"] = None
            state["intent"] = None
            appts = self.clinic.find(phone)
            if not appts:
                return {
                    "reply": self._t(
                        lang,
                        f"I found no upcoming appointments for {phone}.",
                        f"{phone} என்ற எண்ணுக்கு வரவிருக்கும் முன்பதிவுகள் எதுவும் இல்லை.",
                    ),
                    "language": lang,
                    "appointments": [],
                }
            return {
                "reply": self._t(
                    lang,
                    f"I found {len(appts)} upcoming appointment(s) for {phone}.",
                    f"{phone} எண்ணுக்கு {len(appts)} முன்பதிவு(கள்) உள்ளன.",
                ),
                "language": lang,
                "appointments": appts,
            }

        # 7. Doctor availability query
        if any(k in low for k in ("hours", "timing", "open", "நேரம்")):
            is_open, label = clinic_is_open()
            return {
                "reply": self._t(
                    lang,
                    f"Clinic hours are {CLINIC_HOURS_TEXT}. Closed Sundays. Right now: {label}.",
                    f"மருத்துவமனை நேரம்: திங்கள் முதல் சனி வரை, காலை 10:00–13:00 மற்றும் மாலை 16:00–19:00 IST. ஞாயிறு விடுமுறை.",
                ),
                "language": lang,
            }

        if any(k in low for k in ("doctors", "who", "மருத்துவர்")) and "book" not in low:
            docs = ", ".join(f"{n} ({s})" for n, s in DOCTORS.items())
            return {
                "reply": self._t(
                    lang,
                    f"Our doctors are {docs}. Who would you like to see?",
                    f"எங்கள் மருத்துவர்கள்: Dr. Priya (பொது மருத்துவர்), Dr. Arun (பல் மருத்துவர்). யாரைப் பார்க்க விரும்புகிறீர்கள்?",
                ),
                "language": lang,
            }

        # 8. Booking flow (matches agent.py: check free slots, offer max 3, read back & confirm!)
        wants_book = any(
            k in low
            for k in ("book", "appointment", "see", "visit", "slot", "free", "available", "முன்பதிவு", "நேரம் கிடைக்குமா")
        )
        if wants_book or state["intent"] == "book" or (doctor and day) or (doctor and slot_time):
            state["intent"] = "book"
            draft = state["draft"]
            if doctor:
                draft["doctor"] = doctor
            if day:
                draft["day"] = day
            if slot_time:
                draft["time"] = slot_time
            if phone:
                draft["phone"] = phone

            # Capture name if we asked for name
            if state["awaiting"] == "name" and not phone and not slot_time:
                cleaned_name = re.sub(r"^(my name is|i am|this is|i'm)\s+", "", text, flags=re.I).strip()
                if cleaned_name and len(cleaned_name) <= 60:
                    draft["name"] = cleaned_name
                    state["awaiting"] = None

            # Ask for doctor
            if "doctor" not in draft:
                state["awaiting"] = "doctor"
                return {
                    "reply": self._t(
                        lang,
                        "Which doctor would you like to see — Dr. Priya (general physician) or Dr. Arun (dentist)?",
                        "எந்த மருத்துவரைப் பார்க்க விரும்புகிறீர்கள் — Dr. Priya (பொது மருத்துவர்) அல்லது Dr. Arun (பல் மருத்துவர்)?",
                    ),
                    "language": lang,
                    "choices": list(DOCTORS.keys()),
                }

            # Ask for day
            if "day" not in draft:
                state["awaiting"] = "day"
                return {
                    "reply": self._t(
                        lang,
                        f"Which day would you like to see {draft['doctor']}? You can say today, tomorrow, Monday, or a specific date.",
                        f"{draft['doctor']} அவர்களை எந்த நாள் பார்க்க விரும்புகிறீர்கள்? இன்று, நாளை அல்லது தேதியைச் சொல்லவும்.",
                    ),
                    "language": lang,
                }

            # Verify slots for that doctor & day
            free = self.clinic.free_slots(draft["doctor"], draft["day"])
            if not free:
                failed_day = draft.pop("day")
                state["awaiting"] = "day"
                return {
                    "reply": self._t(
                        lang,
                        f"Sorry, there are no free slots for {draft['doctor']} on {failed_day}. Please choose another day.",
                        f"மன்னிக்கவும், {failed_day} அன்று {draft['doctor']} அவர்களுக்கு காலி நேரங்கள் இல்லை. வேறு நாளைத் தேர்ந்தெடுக்கவும்.",
                    ),
                    "language": lang,
                }

            # Prefer morning/evening subset if mentioned
            offered = free
            if any(k in low for k in ("morning", "காலை")):
                morning = [t for t in free if int(t.split(":")[0]) < 13]
                if morning:
                    offered = morning
            elif any(k in low for k in ("evening", "afternoon", "மாலை")):
                evening = [t for t in free if int(t.split(":")[0]) >= 16]
                if evening:
                    offered = evening

            if "time" not in draft or draft["time"] not in free:
                draft.pop("time", None)
                state["awaiting"] = "time"
                top_three = offered[:3]
                return {
                    "reply": self._t(
                        lang,
                        f"Available times for {draft['doctor']} on {draft['day']}: {', '.join(top_three)}. Which time works for you?",
                        f"{draft['day']} அன்று {draft['doctor']} அவர்களுக்கு உள்ள நேரங்கள்: {', '.join(top_three)}. எந்த நேரம் வசதியாக இருக்கும்?",
                    ),
                    "language": lang,
                    "slots": top_three,
                    "doctor": draft["doctor"],
                    "day": draft["day"],
                }

            if "name" not in draft:
                state["awaiting"] = "name"
                return {
                    "reply": self._t(
                        lang,
                        "Got it. What is the patient's full name?",
                        "சரி. நோயாளியின் முழு பெயர் என்ன?",
                    ),
                    "language": lang,
                }

            if "phone" not in draft:
                state["awaiting"] = "phone"
                return {
                    "reply": self._t(
                        lang,
                        "What is your 10-digit phone number?",
                        "உங்கள் 10 இலக்க தொலைபேசி எண் என்ன?",
                    ),
                    "language": lang,
                }

            # All details collected -> read-back confirmation (mirroring agent.py rule!)
            pending = {
                "type": "book",
                "doctor": draft["doctor"],
                "day": draft["day"],
                "time": draft["time"],
                "name": draft["name"],
                "phone": draft["phone"],
            }
            state["pending"] = pending
            state["awaiting"] = "confirm"
            spaced = format_phone_digits(pending["phone"])
            return {
                "reply": self._t(
                    lang,
                    f"Please confirm: {pending['name']} with {pending['doctor']} on {pending['day']} at {pending['time']}, phone {spaced}. Should I book this?",
                    f"உறுதிப்படுத்தவும்: {pending['name']}, {pending['doctor']}, {pending['day']} அன்று {pending['time']} மணி, தொலைபேசி {spaced}. முன்பதிவு செய்யட்டுமா?",
                ),
                "language": lang,
                "pending": pending,
            }

        # Fallback greeting/help
        return {
            "reply": self._t(
                lang,
                "I can book, find, or help manage appointments for Dr. Priya (general physician) and Dr. Arun (dentist). Say 'book dentist tomorrow' or 'find my appointments', or switch to Tamil.",
                "Dr. Priya (பொது மருத்துவர்) மற்றும் Dr. Arun (பல் மருத்துவர்) முன்பதிவுகளைச் செய்ய நான் உதவலாம். 'நாளை பல் மருத்துவர் முன்பதிவு' என்று சொல்லுங்கள்.",
            ),
            "language": lang,
        }


# ---------------------------------------------------------------------------
# HTTP handlers
# ---------------------------------------------------------------------------

def make_app() -> web.Application:
    clinic = Clinic(DB_PATH)
    clinic.con.execute("PRAGMA busy_timeout = 5000")
    chat_mgr = ChatSessionManager(clinic)
    app = web.Application()
    app["clinic"] = clinic
    app["chat"] = chat_mgr

    allowed_origin = os.getenv("ALLOWED_ORIGIN", "").strip()

    @web.middleware
    async def cache_headers(request: web.Request, handler):
        if request.method == "OPTIONS" and request.path.startswith("/api/") and allowed_origin:
            return web.Response(
                status=204,
                headers={
                    "Access-Control-Allow-Origin": allowed_origin,
                    "Access-Control-Allow-Methods": "GET, POST, PATCH, DELETE, OPTIONS",
                    "Access-Control-Allow-Headers": "Content-Type",
                },
            )
        resp = await handler(request)
        if request.path.startswith("/api/"):
            resp.headers["Cache-Control"] = "no-store"
            if allowed_origin:
                resp.headers["Access-Control-Allow-Origin"] = allowed_origin
        else:
            # Browsers may keep the page files, but must ask whether they changed before using them.
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    app.middlewares.append(cache_headers)

    async def handle_index(request: web.Request):
        return web.FileResponse(WEB_DIR / "index.html")

    async def handle_health(request: web.Request):
        return web.json_response({"ok": True, "now_ist": now().strftime("%Y-%m-%d %H:%M:%S")})

    async def handle_config(request: web.Request):
        current = now()
        is_open, status_label = clinic_is_open(current)
        livekit_url = os.getenv("LIVEKIT_URL", "")
        livekit_ready = bool(
            livekit_url and os.getenv("LIVEKIT_API_KEY") and os.getenv("LIVEKIT_API_SECRET")
        )
        return web.json_response(
            {
                "doctors": [
                    {"name": name, "specialty": spec} for name, spec in DOCTORS.items()
                ],
                "times": TIMES,
                "morning_slots": MORNING_SLOTS,
                "evening_slots": EVENING_SLOTS,
                "hours": CLINIC_HOURS_TEXT,
                "languages": [
                    {"id": k, "code": v, "label": "English" if k == "english" else "தமிழ் (Tamil)"}
                    for k, v in LANGUAGES.items()
                ],
                "emergency_number": EMERGENCY_NUMBER,
                "emergency_pattern": EMERGENCY.pattern,
                "now_ist": current.strftime("%Y-%m-%d %H:%M:%S"),
                "today": str(current.date()),
                "is_open": is_open,
                "status_label": status_label,
                "integrations": {
                    "livekit_configured": livekit_ready,
                    "livekit_url": livekit_url if livekit_ready else "",
                    "sarvam_configured": bool(os.getenv("SARVAM_API_KEY")),
                    "sip_configured": bool(
                        os.getenv("STAFF_PHONE_NUMBER") and os.getenv("SIP_OUTBOUND_TRUNK_ID")
                    ),
                },
            }
        )

    async def handle_slots(request: web.Request):
        doctor = request.query.get("doctor", "")
        day = request.query.get("day", str(now().date()))
        try:
            data = get_day_slots(clinic, doctor, day)
        except ValueError as e:
            return json_error(str(e), 400)
        return web.json_response(data)

    async def handle_book(request: web.Request):
        try:
            body = await request.json()
        except Exception:
            return json_error("Invalid JSON body.")
        doctor = str(body.get("doctor", "")).strip()
        day = str(body.get("day", "")).strip()
        slot_time = str(body.get("time", "")).strip()
        name = str(body.get("name", "")).strip()
        phone = str(body.get("phone", "")).strip()
        source = str(body.get("source", "website")).strip()[:24] or "website"
        try:
            appt_id = clinic.book(doctor, day, slot_time, name, phone)
            cleaned_phone = clean_phone(phone)
        except ValueError as e:
            return json_error(str(e), 400)
        log_event(f"{source}-{uuid.uuid4().hex[:8]}", "booked")
        return web.json_response(
            {
                "id": appt_id,
                "doctor": doctor,
                "specialty": DOCTORS[doctor],
                "day": day,
                "time": slot_time,
                "start": f"{day} {slot_time}",
                "name": name,
                "phone": cleaned_phone,
                "phone_spaced": format_phone_digits(cleaned_phone),
            },
            status=201,
        )

    async def handle_find(request: web.Request):
        phone = request.query.get("phone", "")
        try:
            cleaned = clean_phone(phone)
            appts = clinic.find(cleaned)
        except ValueError as e:
            return json_error(str(e), 400)
        for a in appts:
            a["specialty"] = DOCTORS.get(a["doctor"], "")
            d_part, t_part = a["start"].split(" ", 1)
            a["day"] = d_part
            a["time"] = t_part
        return web.json_response({"phone": cleaned, "appointments": appts})

    async def handle_schedule(request: web.Request):
        day = request.query.get("day") or None
        doctor = request.query.get("doctor") or None
        upcoming = request.query.get("upcoming", "").lower() in ("1", "true", "yes")
        try:
            items = list_schedule(clinic, day=day, doctor=doctor, upcoming_only=upcoming)
        except ValueError as e:
            return json_error(str(e), 400)
        return web.json_response({"appointments": items, "count": len(items)})

    async def handle_reschedule(request: web.Request):
        try:
            appt_id = int(request.match_info["id"])
        except ValueError:
            return json_error("Invalid appointment ID.")
        try:
            body = await request.json()
        except Exception:
            return json_error("Invalid JSON body.")
        phone = str(body.get("phone", ""))
        day = str(body.get("day", ""))
        slot_time = str(body.get("time", ""))
        try:
            clinic.reschedule(appt_id, phone, day, slot_time)
        except ValueError as e:
            return json_error(str(e), 400)
        log_event(f"website-{uuid.uuid4().hex[:8]}", "rescheduled")
        return web.json_response({"ok": True, "id": appt_id, "day": day, "time": slot_time})

    async def handle_cancel(request: web.Request):
        try:
            appt_id = int(request.match_info["id"])
        except ValueError:
            return json_error("Invalid appointment ID.")
        phone = request.query.get("phone", "")
        if not phone and request.can_read_body:
            try:
                body = await request.json()
                phone = str(body.get("phone", ""))
            except Exception:
                pass
        try:
            clinic.cancel(appt_id, phone)
        except ValueError as e:
            return json_error(str(e), 400)
        log_event(f"website-{uuid.uuid4().hex[:8]}", "cancelled")
        return web.json_response({"ok": True, "id": appt_id})

    async def handle_analytics(request: web.Request):
        return web.json_response(read_analytics(clinic))

    async def handle_chat(request: web.Request):
        try:
            body = await request.json()
        except Exception:
            return json_error("Invalid JSON body.")
        session_id = str(body.get("session_id") or uuid.uuid4().hex)
        message = str(body.get("message", ""))
        language = body.get("language")
        result = chat_mgr.handle(session_id, message, explicit_lang=language)
        result["session_id"] = session_id
        return web.json_response(result)

    async def handle_emergency_check(request: web.Request):
        try:
            body = await request.json()
        except Exception:
            return json_error("Invalid JSON body.")
        text = str(body.get("text", ""))
        m = EMERGENCY.search(text)
        return web.json_response(
            {
                "is_emergency": bool(m),
                "matched": m.group(0) if m else None,
                "emergency_number": EMERGENCY_NUMBER,
            }
        )

    async def handle_livekit_token(request: web.Request):
        lk_url = os.getenv("LIVEKIT_URL", "").strip()
        lk_key = os.getenv("LIVEKIT_API_KEY", "").strip()
        lk_secret = os.getenv("LIVEKIT_API_SECRET", "").strip()
        if not (lk_url and lk_key and lk_secret):
            return json_error(
                "Voice calling is temporarily unavailable. Please use the chat or booking form.",
                503,
            )
        try:
            body = await request.json()
        except Exception:
            body = {}
        name = str(body.get("name") or "Website Visitor").strip()[:40]
        language = str(body.get("language") or "english").strip().lower()
        room_name = f"clinic-web-{uuid.uuid4().hex[:8]}"
        identity = f"visitor-{uuid.uuid4().hex[:6]}"
        token = (
            livekit_api.AccessToken(lk_key, lk_secret)
            .with_identity(identity)
            .with_name(name)
            .with_metadata(json.dumps({"language": language, "source": "website"}))
            .with_ttl(timedelta(minutes=30))
            .with_grants(
                livekit_api.VideoGrants(
                    room_join=True,
                    room=room_name,
                    can_publish=True,
                    can_subscribe=True,
                    can_publish_data=True,
                )
            )
            .to_jwt()
        )
        return web.json_response(
            {
                "url": lk_url,
                "token": token,
                "room": room_name,
                "identity": identity,
            }
        )

    app.router.add_get("/", handle_index)
    app.router.add_get("/api/health", handle_health)
    app.router.add_get("/api/config", handle_config)
    app.router.add_get("/api/slots", handle_slots)
    app.router.add_post("/api/appointments", handle_book)
    app.router.add_get("/api/appointments/find", handle_find)
    app.router.add_get("/api/appointments/schedule", handle_schedule)
    app.router.add_patch("/api/appointments/{id}/reschedule", handle_reschedule)
    app.router.add_delete("/api/appointments/{id}", handle_cancel)
    app.router.add_get("/api/analytics", handle_analytics)
    app.router.add_post("/api/chat", handle_chat)
    app.router.add_post("/api/emergency-check", handle_emergency_check)
    app.router.add_post("/api/livekit/token", handle_livekit_token)
    app.router.add_static("/static/", path=WEB_DIR, name="static")

    return app


if __name__ == "__main__":
    default_host = "0.0.0.0" if os.getenv("PORT") else "127.0.0.1"
    host = os.getenv("WEB_HOST", default_host)
    port = int(os.getenv("PORT") or os.getenv("WEB_PORT", "8080"))
    print(f"Clinic Receptionist Web UI running at http://{host}:{port}")
    web.run_app(make_app(), host=host, port=port, print=None)
