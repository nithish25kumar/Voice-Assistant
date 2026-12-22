from datetime import timedelta

import pytest

from db import Clinic, now


def next_monday():
    d = now().date()
    return str(d + timedelta(days=7 - d.weekday()))


def test_book_move_cancel():
    c, day = Clinic(":memory:"), next_monday()
    i = c.book("Dr. Arun", day, "10:00", "Ravi", "+91 98765 43210")
    with pytest.raises(ValueError):  # no double booking
        c.book("Dr. Arun", day, "10:00", "Sita", "9123456780")
    with pytest.raises(ValueError):  # someone else's appointment
        c.cancel(i, "9123456780")
    c.reschedule(i, "9876543210", day, "11:00")
    assert "10:00" in c.free_slots("Dr. Arun", day)
    c.cancel(i, "9876543210")
    assert c.find("9876543210") == []


def test_bad_input():
    c = Clinic(":memory:")
    with pytest.raises(ValueError):
        c.book("Dr. Arun", next_monday(), "10:00", "Ravi", "12345")
    assert c.free_slots("Dr. Arun", "2020-01-06") == []


def test_forgiving_input():
    c, day = Clinic(":memory:"), next_monday()
    i = c.book("the dentist", day, "4:30 PM", "Ravi", "9876543210")
    assert c.find("9876543210")[0]["start"] == f"{day} 16:30"
    # The same request again is the same booking, not a clash.
    assert c.book("dr arun", day, "16:30", "Ravi", "9876543210") == i
    with pytest.raises(ValueError, match="17:00"):  # a refusal says what is free
        c.book("Arun", day, "16:30", "Sita", "9123456780")
    with pytest.raises(ValueError):
        c.book("Dr. Nobody", day, "10:00", "Ravi", "9876543210")
