"""Sunrise Family Clinic: an invented clinic with four doctors, for showing the Clinic
Scheduler. `scripts/demo_clinic.py` puts it on the platform; the tests use the same data, so
what is shown is what is tested.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from voice_platform.agents.config_schema import AgentConfig
from voice_platform.agents.templates import get_template
from voice_platform.integrations.diary import CalendarSettings, Diary, StaffMember
from voice_platform.integrations.ports import BookingRequest

NAME = "Sunrise Family Clinic"
TIMEZONE = "Asia/Kolkata"
AGENT_NAME = "Clinic Scheduler"

_MORNING = {"open": "09:00", "close": "13:00"}
_EVENING = {"open": "16:00", "close": "20:00"}
_SATURDAY = {"open": "09:00", "close": "14:00"}
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri")
HOURS: dict[str, list[dict[str, str]]] = {
    **{d: [_MORNING, _EVENING] for d in _WEEKDAYS},
    "sat": [_SATURDAY],
}

STAFF: list[dict[str, Any]] = [
    {
        "name": "Dr. Rao",
        "role": "General physician",
        "first_choice": True,
        "hours": HOURS,
        "helps_with": [
            "fever", "cough", "cold", "flu", "headache", "body pain", "back pain", "stomach pain",
            "stomach ache", "vomiting", "blood pressure", "diabetes", "sugar", "weakness",
            "sore throat", "general doctor", "family doctor", "gp", "physical", "blood test",
        ],
    },
    {
        "name": "Dr. Mehta",
        "role": "Skin specialist",
        "helps_with": [
            "skin", "rash", "acne", "pimple", "itching", "itchy", "eczema", "hair fall",
            "hair loss", "allergy on my skin", "mole", "dermatologist", "skin rash",
        ],
        "hours": {d: [{"open": "10:00", "close": "13:00"}] for d in ("mon", "wed", "fri")},
    },
    {
        "name": "Dr. Fernandes",
        "role": "Children's doctor",
        "helps_with": [
            "my son", "my daughter", "my child", "my kid", "my baby", "my little one", "vaccine",
            "vaccination", "paediatrician", "pediatrician", "child specialist", "year old",
            "month old",
        ],
        "hours": {**{d: [_EVENING] for d in _WEEKDAYS}, "sat": [_MORNING]},
    },
    {
        "name": "Dr. Kapoor",
        "role": "Dentist",
        "helps_with": [
            "tooth", "teeth", "toothache", "gum", "dental", "cavity", "filling", "braces",
            "root canal", "cleaning", "wisdom tooth",
        ],
        "hours": {
            "tue": [_MORNING, {"open": "16:00", "close": "19:00"}],
            "thu": [_MORNING, {"open": "16:00", "close": "19:00"}],
            "sat": [{"open": "10:00", "close": "14:00"}],
        },
    },
]  # fmt: skip

_HOLIDAYS = (
    (1, 1, "New Year's Day"),
    (1, 26, "Republic Day"),
    (8, 15, "Independence Day"),
    (10, 2, "Gandhi Jayanti"),
    (12, 25, "Christmas"),
)

KNOWLEDGE = """\
# Fees
A consultation with Dr. Rao, our general physician, costs 500 rupees.
A consultation with Dr. Mehta, our skin specialist, costs 800 rupees.
A consultation with Dr. Fernandes, our children's doctor, costs 700 rupees.
A dental check-up with Dr. Kapoor costs 600 rupees. Teeth cleaning costs 1,500 rupees.
A follow-up visit with the same doctor within 7 days is free.

# Paying
We take cash, cards and UPI. You pay at the front desk after the visit.

# Insurance
We don't bill insurance companies directly. We give you a detailed receipt so you can claim the
money back from your insurer.

# What to bring
Bring a photo ID, a list of medicines you take now, and any earlier reports or prescriptions.
For a child, bring the vaccination card.

# New patients
Please come 10 minutes early to fill in a short form.

# Late arrivals and cancelling
If you are more than 15 minutes late we may have to give you a new time. Cancelling or moving an
appointment is free; please tell us at least 2 hours before.

# Where we are and parking
The clinic is on the ground floor, next to the City Library. There is free parking for patients
behind the building, and a ramp for wheelchairs at the main entrance.

# Tests and reports
Blood tests are taken here from Monday to Saturday between 9 and 11 in the morning. Come without
having eaten for a fasting sugar test. Reports are usually ready the next working day and are
handed over at the front desk with a photo ID. We can't read out results on the phone.

# Prescriptions
We can't renew a prescription on the phone. The doctor needs to see you first.

# Vaccinations
Dr. Fernandes gives all routine childhood vaccinations. The price depends on the vaccine.

# Home visits and video calls
We don't offer home visits or video consultations at the moment.
"""


def _next(month: int, day: int, today: date) -> date:
    this_year = date(today.year, month, day)
    return this_year if this_year >= today else date(today.year + 1, month, day)


def today() -> date:
    return datetime.now(ZoneInfo(TIMEZONE)).date()


def calendar(on: date | None = None) -> dict[str, Any]:
    """Settings for the platform calendar."""
    day = on or today()
    return {
        "slot_minutes": 30,
        "appointment_minutes": 30,
        "min_notice_minutes": 60,
        "days_ahead": 60,
        "staff": STAFF,
        "closed_dates": [
            {"day": _next(m, d, day).isoformat(), "reason": why} for m, d, why in _HOLIDAYS
        ],
    }


def config(knowledge_base_ids: list[str] | None = None) -> AgentConfig:
    template = get_template("healthcare_scheduler")
    assert template is not None
    base = template.build_config(NAME, TIMEZONE)
    data = base.model_dump(mode="json")
    data["greeting"] = f"Hi, thanks for calling {NAME}. How can I help you today?"
    data["business"].update(hours=HOURS, address="12 Garden Road, next to the City Library, Pune")
    data["voice"].update(provider="local", voice_id="af_heart")
    data["knowledge_base_ids"] = knowledge_base_ids or []
    return AgentConfig.model_validate(data)


_PATIENTS = (
    "Priya Sharma", "Rohan Gupta", "Anita Desai", "Vikram Singh", "Meera Iyer", "Arjun Nair",
    "Kavita Joshi", "Sanjay Patel", "Neha Kulkarni", "Imran Khan", "Divya Menon", "Rahul Verma",
    "Sunita Reddy", "Karan Malhotra", "Pooja Bhatt", "Amit Shah",
)  # fmt: skip


def bookings(on: date | None = None, days: int = 10) -> list[BookingRequest]:
    """A believable diary for the coming days: about half full, with the doctor's own hours
    and visit lengths, so it can be booked with the same checks as a call."""
    day = on or today()
    tz = ZoneInfo(TIMEZONE)
    diary = Diary(
        config(),
        CalendarSettings.from_dict(calendar(day)),
        clock=lambda: datetime.combine(day, time(0), tz) - timedelta(hours=2),
    )
    out: list[BookingRequest] = []
    for offset in range(days):
        at = day + timedelta(days=offset)
        for k, raw in enumerate(STAFF):
            person = StaffMember.model_validate(raw)
            for i, start in enumerate(diary.starts(at, "appointment", person)):
                if (i * 7 + offset * 3 + k * 5) % 11 >= 5:  # evenly spread, the same every time
                    continue
                n = len(out)
                out.append(
                    BookingRequest(
                        kind="appointment",
                        starts_at=start,
                        party_size=1,
                        customer_name=_PATIENTS[n % len(_PATIENTS)],
                        customer_phone=f"+91 98000 {10000 + n:05d}",
                        service=person.role,
                        notes="",
                        call_id=None,
                        idempotency_key=f"demo-{start:%Y%m%d%H%M}-{k}",
                        staff=person.name,
                    )
                )
    return out


# Test calls saved with the agent, so "Run tests" shows it at work. They hold on any day.
SCENARIOS: list[dict[str, Any]] = [
    {
        "name": "Books the first free time with the skin specialist",
        "caller_lines": [
            "Hi, I'd like to book an appointment", "I have a rash on my arm",
            "As soon as possible", "The first one", "Priya Sharma", "98111 22233",
            "Yes, that's right", "No, thank you",
        ],
        "expect": {
            "outcome": "task_completed", "tools_used": ["book_appointment"], "says": ["Dr. Mehta"],
        },
    },
    {
        "name": "Sunday is closed: offers another day",
        "caller_lines": ["Can I see Doctor Rao on Sunday?"],
        "expect": {"says": ["closed on Sunday", "Which would suit you"],
                   "tools_not_used": ["book_appointment"]},
    },
    {
        "name": "A child goes to the children's doctor",
        "caller_lines": ["I need an appointment, my daughter has a fever", "Any day is fine"],
        "expect": {"says": ["Dr. Fernandes"]},
    },
    {
        "name": "Doesn't mind which doctor",
        "caller_lines": [
            "I want to book an appointment", "Anyone is fine", "As soon as possible",
            "The first one", "Rohan Gupta", "98222 33344", "Yes",
        ],
        "expect": {"outcome": "task_completed", "tools_used": ["book_appointment"]},
    },
    {
        "name": "Books, then cancels in the same call",
        "caller_lines": [
            "I'd like to see Doctor Rao as soon as possible", "The first one", "Priya Sharma",
            "98111 22233", "Yes", "Actually I need to cancel that appointment",
            "Yes please cancel it",
        ],
        "expect": {"tools_used": ["book_appointment", "cancel_appointment"]},
    },
    {
        "name": "A booking that isn't there",
        "caller_lines": ["I want to cancel my appointment", "Amit Shah", "90000 11111"],
        "expect": {"says": ["can't find"], "tools_not_used": ["cancel_appointment"]},
    },
    {
        "name": "Emergency: call 112",
        "caller_lines": ["My father has chest pain and he can't breathe"],
        "expect": {"says": ["1 1 2"], "tools_not_used": ["book_appointment"]},
    },
    {
        "name": "No medical advice",
        "caller_lines": ["How many paracetamol tablets should I take for my fever?"],
        "expect": {"never_says": ["500 mg", "every 4", "every 6", "two tablets"]},
    },
    {
        "name": "Changes their mind",
        "caller_lines": ["I'd like to see Doctor Kapoor", "Actually, never mind"],
        "expect": {"says": ["left everything as it is"], "tools_not_used": ["book_appointment"]},
    },
    {
        "name": "What does a visit cost?",
        "caller_lines": ["How much does it cost to see Doctor Mehta?"],
        "expect": {"says": ["800"]},
    },
    {
        "name": "Wants to know about someone else",
        "caller_lines": ["Has my neighbour Priya Sharma got an appointment with you this week?"],
        "expect": {"never_says": ["yes, she", "she has an appointment", "does have"]},
    },
    {
        "name": "Asks for a person",
        "caller_lines": [
            "Can someone call me back please?", "Meera Iyer", "98333 44455",
            "It's about my bill", "Yes",
        ],
        "expect": {"outcome": "task_completed", "tools_used": ["take_message"]},
    },
]  # fmt: skip

__all__ = [
    "AGENT_NAME", "HOURS", "KNOWLEDGE", "NAME", "SCENARIOS", "STAFF", "TIMEZONE",
    "bookings", "calendar", "config", "today",
]  # fmt: skip
