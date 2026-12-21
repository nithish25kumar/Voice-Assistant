"""SQLite storage for appointments. All times are clinic local time (IST)."""
import os
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
DOCTORS = {"Dr. Priya": "general physician", "Dr. Arun": "dentist"}
TIMES = [f"{h:02d}:{m:02d}" for h in (10, 11, 12, 16, 17, 18) for m in (0, 30)]


def now():
    return datetime.now(IST).replace(tzinfo=None)


class Clinic:
    def __init__(self, path=None):
        db_path = path if path is not None else os.getenv("DB_PATH", "clinic.db")
        if db_path != ":memory:":
            parent = os.path.dirname(db_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
        self.con = sqlite3.connect(db_path, timeout=10)
        self.con.execute("PRAGMA journal_mode=WAL;")
        self.con.execute("PRAGMA busy_timeout=5000;")
        self.con.executescript("""
            CREATE TABLE IF NOT EXISTS appt(
                id INTEGER PRIMARY KEY, doctor TEXT, start TEXT,
                name TEXT, phone TEXT, UNIQUE(doctor, start));
        """)

    def free_slots(self, doctor, day):
        if doctor not in DOCTORS:
            raise ValueError(f"Unknown doctor. Choose from: {', '.join(DOCTORS)}")
        d = date.fromisoformat(day)
        if d.weekday() == 6:  # closed on Sunday
            return []
        taken = {r[0] for r in self.con.execute(
            "SELECT start FROM appt WHERE doctor=? AND start LIKE ?", (doctor, day + "%"))}
        return [t for t in TIMES
                if f"{day} {t}" not in taken
                and datetime.fromisoformat(f"{day} {t}") > now()]

    def _check(self, doctor, day, time):
        if time not in self.free_slots(doctor, day):
            raise ValueError("That slot is not available. Check free slots again.")

    def book(self, doctor, day, time, name, phone):
        phone = clean_phone(phone)
        if not name.strip():
            raise ValueError("The caller's name is required.")
        self._check(doctor, day, time)
        try:
            with self.con:
                cur = self.con.execute(
                    "INSERT INTO appt(doctor,start,name,phone) VALUES(?,?,?,?)",
                    (doctor, f"{day} {time}", name.strip(), phone))
        except sqlite3.IntegrityError:  # another call took it first
            raise ValueError("That slot was just taken.")
        return cur.lastrowid

    def find(self, phone):
        rows = self.con.execute(
            "SELECT id,doctor,start,name FROM appt WHERE phone=? AND start>? ORDER BY start",
            (clean_phone(phone), now().strftime("%Y-%m-%d %H:%M")))
        return [dict(zip(("id", "doctor", "start", "name"), r)) for r in rows]

    def _owned(self, appt_id, phone):
        for a in self.find(phone):
            if a["id"] == appt_id:
                return a
        raise ValueError("No upcoming appointment with that id for this phone number.")

    def cancel(self, appt_id, phone):
        self._owned(appt_id, phone)
        with self.con:
            self.con.execute("DELETE FROM appt WHERE id=?", (appt_id,))

    def reschedule(self, appt_id, phone, day, time):
        a = self._owned(appt_id, phone)
        self._check(a["doctor"], day, time)
        try:
            with self.con:
                self.con.execute("UPDATE appt SET start=? WHERE id=?", (f"{day} {time}", appt_id))
        except sqlite3.IntegrityError:
            raise ValueError("That slot was just taken.")


def clean_phone(phone):
    digits = "".join(c for c in phone if c.isdigit())[-10:]
    if len(digits) != 10:
        raise ValueError("A 10-digit phone number is required.")
    return digits
