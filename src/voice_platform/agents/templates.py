"""Industry templates. A template is data: default configuration for a new agent.

Templates never contain code. Businesses customize the copy in their agent's draft; the
template itself is untouched, so one engine serves every industry.
Industry tools that need an integration (bookings, CRMs, policy systems) are listed so the
agent is ready for them; until the integration is connected they are unavailable and the
agent offers a message or a person instead.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from voice_platform.agents.config_schema import AgentConfig


@dataclass(frozen=True)
class Template:
    key: str
    name: str
    industry: str
    description: str
    defaults: dict[str, Any]
    # Shown in the builder's knowledge step: what this kind of business should upload.
    suggested_knowledge: tuple[str, ...] = ()

    def build_config(self, business_name: str, timezone: str) -> AgentConfig:
        data = {**self.defaults, "business": {"name": business_name, "timezone": timezone}}
        return AgentConfig.model_validate(data)


def _callback_workflow() -> dict[str, Any]:
    """Works today with no integrations: collects details and saves a message."""
    return {
        "key": "callback",
        "name": "Callback request",
        "triggers": ["callback", "message", "call back", "call me"],
        "steps": [
            {"slot": "caller_name", "question": "What's your name?", "kind": "name"},
            {
                "slot": "callback_number",
                "question": "What's the best number to reach you?",
                "kind": "phone",
            },
            {"slot": "topic", "question": "What would you like us to call you about?"},
        ],
        "action": {
            "tool": "take_message",
            "arguments": {
                "caller_name": "{caller_name}",
                "callback_number": "{callback_number}",
                "message": "{topic}",
            },
        },
        "done_message": "Thanks, I've passed your message on. Someone will call you back soon.",
    }


# How callers ask for a visit. "Available" alone isn't here: "is parking available?".
_VISIT_WORDS = [
    "appointment", "booking", "book", "check-up", "check up", "checkup", "consultation",
    "see a doctor", "see the doctor", "see doctor", "visit the doctor", "doctor available",
    "doctor is available", "doctor is free", "slot",
]  # fmt: skip
_DENTAL_WORDS = [
    "cleaning", "see a dentist", "see the dentist", "dentist available", "dentist is available",
    "toothache", "tooth ache", "tooth hurts", "teeth hurt", "my tooth", "my teeth", "gums",
    "filling", "braces", "root canal",
]  # fmt: skip


def _visit_workflows(extra_triggers: list[str]) -> list[dict[str, Any]]:
    """Book, move and cancel a visit. Who it's with is only asked where the calendar lists
    people; moving and cancelling need the name and phone number the visit was booked with."""
    name = {"slot": "customer_name", "question": "What's the patient's full name?", "kind": "name"}
    phone = {
        "slot": "customer_phone",
        "question": "And what's the best phone number for you?",
        "kind": "phone",
    }
    whose = {**name, "question": "What name is the appointment under?"}
    booked = {**phone, "question": "And what phone number was it booked with?"}
    day = {"slot": "date", "question": "What day would you like?", "kind": "date"}
    at = {"slot": "time", "question": "What time suits you?", "kind": "time"}
    who = {"customer_name": "{customer_name}", "customer_phone": "{customer_phone}"}
    when = {"date": "{date}", "time": "{time}"}
    return [
        {
            "key": "cancel_visit",
            "name": "Cancel an appointment",
            "triggers": ["cancel", "can't make it", "won't be able to come", "can't come"],
            "steps": [whose, booked],
            "action": {"tool": "cancel_appointment", "arguments": who},
            "done_message": "Your appointment is cancelled.",
        },
        {
            "key": "move_visit",
            "name": "Move an appointment",
            "triggers": [
                "reschedule",
                "move my",
                "move the",
                "move an",
                "change my appointment",
                "change the appointment",
                "change my booking",
                "postpone",
                "different time",
                "different day",
            ],
            "steps": [whose, booked, day, at],
            "action": {"tool": "reschedule_appointment", "arguments": {**who, **when}},
            "done_message": "Your appointment has been moved.",
        },
        {
            "key": "appointment",
            "name": "Book an appointment",
            "triggers": [*_VISIT_WORDS, *extra_triggers],
            "steps": [
                {
                    "slot": "doctor",
                    "question": "What's the visit for, or which doctor would you like to see?",
                    "kind": "staff",
                },
                day,
                at,
                name,
                phone,
            ],
            "action": {
                "tool": "book_appointment",
                "arguments": {"staff": "{doctor}", **when, **who},
            },
            "done_message": "You're all booked in.",
        },
        _callback_workflow(),
    ]


def _booking_workflow(
    key: str, name: str, triggers: list[str], tool: str, size_question: str | None
) -> dict[str, Any]:
    steps = [
        {"slot": "date", "question": "What day would you like?", "kind": "date"},
        {"slot": "time", "question": "What time suits you?", "kind": "time"},
    ]
    if size_question:
        steps.append({"slot": "party_size", "question": size_question, "kind": "number"})
    steps.append(
        {"slot": "customer_name", "question": "What name should I put it under?", "kind": "name"}
    )
    args = {"date": "{date}", "time": "{time}", "customer_name": "{customer_name}"}
    if size_question:
        args["party_size"] = "{party_size}"
    return {
        "key": key,
        "name": name,
        "triggers": triggers,
        "steps": steps,
        "action": {"tool": tool, "arguments": args},
    }


_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri")
_MESSAGE_AND_TRANSFER = (
    {"name": "take_message", "scopes": ["messages:create"]},
    {"name": "transfer_to_human"},
)
_SENSITIVE = [
    "caller_requests_human",
    "repeated_failure",
    "tool_unavailable",
    "sensitive_request",
]

TEMPLATES: dict[str, Template] = {
    t.key: t
    for t in (
        Template(
            key="generic_receptionist",
            name="Receptionist",
            industry="general",
            description="Answers questions about the business, takes messages and transfers "
            "callers to a person when needed.",
            defaults={
                "purpose": "Answer common questions, take messages, and connect callers "
                "to the right person.",
                "greeting": "Hi, thanks for calling. How can I help you today?",
                "tools": [
                    {"name": "get_hours"},
                    {"name": "transfer_to_human"},
                    {"name": "take_message", "scopes": ["messages:create"]},
                ],
                "workflows": [_callback_workflow()],
            },
        ),
        Template(
            key="restaurant_receptionist",
            name="Restaurant Receptionist",
            industry="restaurant",
            description="Takes table reservations, answers menu and hours questions, and "
            "hands off to staff for anything else.",
            defaults={
                "purpose": "Book, change and cancel table reservations, and answer questions "
                "about hours, menu and location.",
                "greeting": "Hi, thanks for calling. Would you like to book a table, "
                "or can I help with something else?",
                "business_rules": [
                    "Reservations are for parties of 1 to 10. Larger groups: offer a callback.",
                    "Always confirm date, time, party size and name before booking.",
                ],
                "tools": [
                    {"name": "get_hours"},
                    {"name": "check_availability", "scopes": ["reservations:read"]},
                    {"name": "create_reservation", "scopes": ["reservations:create"]},
                    {"name": "cancel_reservation", "scopes": ["reservations:cancel"]},
                    {"name": "send_confirmation", "scopes": ["messages:send"]},
                    {"name": "take_message", "scopes": ["messages:create"]},
                    {"name": "transfer_to_human"},
                ],
                "workflows": [
                    _booking_workflow(
                        "reservation",
                        "Table reservation",
                        ["reservation", "book a table", "booking", "table"],
                        "create_reservation",
                        "How many people?",
                    ),
                    _callback_workflow(),
                ],
            },
        ),
        Template(
            key="dental_receptionist",
            name="Dental Receptionist",
            industry="dental",
            description="Books and moves dental appointments, answers questions about "
            "treatments, prices and insurance, and routes dental emergencies.",
            defaults={
                "purpose": "Book, reschedule and cancel dental appointments and answer "
                "questions about treatments, prices, insurance and the clinic.",
                "greeting": "Hi, thanks for calling. Would you like to book an appointment, "
                "or can I help with something else?",
                "personality": {"tone": "calm", "verbosity": "brief"},
                "business_rules": [
                    "Never give a diagnosis or treatment advice; offer an appointment instead.",
                    "Severe pain, swelling or bleeding: offer the earliest emergency slot or "
                    "a person right away.",
                    "Confirm the patient's name, phone number and the appointment time before "
                    "booking.",
                ],
                "safety": {"emergency_number": "112"},
                "escalation": {"triggers": _SENSITIVE},
                "tools": [
                    {"name": "get_hours"},
                    {"name": "get_appointment_slots", "scopes": ["appointments:read"]},
                    {"name": "book_appointment", "scopes": ["appointments:create"]},
                    {"name": "reschedule_appointment", "scopes": ["appointments:update"]},
                    {"name": "cancel_appointment", "scopes": ["appointments:cancel"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
                "workflows": _visit_workflows(_DENTAL_WORDS),
            },
            suggested_knowledge=(
                "Treatments and prices",
                "Insurance accepted",
                "Clinic address and parking",
                "First-visit instructions",
            ),
        ),
        Template(
            key="healthcare_scheduler",
            name="Clinic Scheduler",
            industry="healthcare",
            description="Schedules visits with the right doctor, answers practical questions "
            "and never gives medical advice. Emergencies are told to call 112.",
            defaults={
                "purpose": "Find the right doctor and book, reschedule or cancel visits, and "
                "answer practical questions about the clinic.",
                "greeting": "Hi, thanks for calling the clinic. How can I help you today?",
                "personality": {"tone": "calm", "verbosity": "brief"},
                "business_rules": [
                    "Never give medical advice, a diagnosis or medication guidance. Say a doctor "
                    "needs to see them, and offer an appointment.",
                    "If the caller describes an emergency (chest pain, trouble breathing, "
                    "heavy bleeding, unconsciousness), tell them to call 112 now. "
                    "Don't mention 112 otherwise.",
                    "Only discuss a patient's appointments after confirming their name and "
                    "the phone number they were booked with. Never say who else is a "
                    "patient, or discuss somebody else's visit with a friend or colleague.",
                ],
                "safety": {
                    "forbidden_topics": ["medical advice", "diagnosis", "prescriptions"],
                    "emergency_number": "112",
                },
                "escalation": {"triggers": [*_SENSITIVE, "high_frustration"]},
                "tools": [
                    {"name": "get_hours"},
                    {"name": "find_provider", "scopes": ["providers:read"]},
                    {"name": "get_appointment_slots", "scopes": ["appointments:read"]},
                    {"name": "book_appointment", "scopes": ["appointments:create"]},
                    {"name": "reschedule_appointment", "scopes": ["appointments:update"]},
                    {"name": "cancel_appointment", "scopes": ["appointments:cancel"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
                "workflows": _visit_workflows([]),
            },
            suggested_knowledge=(
                "Doctors and specialities",
                "Consultation fees",
                "Visiting hours and location",
                "What to bring",
            ),
        ),
        Template(
            key="insurance_support",
            name="Insurance Support",
            industry="insurance",
            description="Helps policyholders with policy and claim questions after verifying "
            "who they are, starts claim requests and books callbacks.",
            defaults={
                "purpose": "Answer policy and claim questions for verified customers, start "
                "claim requests and schedule callbacks with an advisor.",
                "greeting": "Hi, thanks for calling. How can I help with your policy today?",
                "personality": {"tone": "professional", "verbosity": "brief"},
                "business_rules": [
                    "Verify the customer (policy number and date of birth) before sharing any "
                    "policy or claim details.",
                    "Never promise that a claim will be approved or state a payout amount.",
                    "Never give financial or legal advice; offer an advisor callback.",
                ],
                "escalation": {"triggers": [*_SENSITIVE, "high_frustration"]},
                "tools": [
                    {"name": "verify_customer", "scopes": ["customers:verify"]},
                    {"name": "get_policy", "scopes": ["policies:read"]},
                    {"name": "get_claim", "scopes": ["claims:read"]},
                    {"name": "create_claim_request", "scopes": ["claims:create"]},
                    {"name": "schedule_callback", "scopes": ["callbacks:create"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
            },
            suggested_knowledge=(
                "Products and coverage summaries",
                "How to file a claim",
                "Documents needed",
                "Office hours and branches",
            ),
        ),
        Template(
            key="real_estate_lead",
            name="Real Estate Lead Qualifier",
            industry="real_estate",
            description="Answers property enquiries, learns what the caller is looking for "
            "and books site visits with an agent.",
            defaults={
                "purpose": "Answer questions about listed properties, find out the caller's "
                "budget, area and timing, and book site visits.",
                "greeting": "Hi, thanks for calling. Are you looking to buy, rent, or ask "
                "about a specific property?",
                "personality": {"tone": "upbeat", "verbosity": "brief"},
                "business_rules": [
                    "Ask for budget, preferred area, property type and move-in timing, one "
                    "question at a time.",
                    "Never quote a price or availability that is not in the listings.",
                ],
                "tools": [
                    {"name": "search_properties", "scopes": ["properties:read"]},
                    {"name": "get_property", "scopes": ["properties:read"]},
                    {"name": "schedule_viewing", "scopes": ["viewings:create"]},
                    {"name": "send_property_details", "scopes": ["messages:send"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
            },
            suggested_knowledge=("Current listings", "Areas you cover", "Fees and process"),
        ),
        Template(
            key="hotel_front_desk",
            name="Hotel Front Desk",
            industry="hotel",
            description="Answers questions about rooms, rates and facilities, takes booking "
            "requests and helps guests during their stay.",
            defaults={
                "purpose": "Answer questions about rooms, rates, facilities and check-in, take "
                "booking requests and pass guest requests to staff.",
                "greeting": "Hi, thanks for calling. How can I help with your stay?",
                "business_rules": [
                    "Confirm dates, number of guests, room type and name before any booking.",
                    "Never confirm a rate or room that is not in the hotel's information.",
                ],
                "tools": [
                    {"name": "get_hours"},
                    {"name": "check_availability", "scopes": ["reservations:read"]},
                    {"name": "create_reservation", "scopes": ["reservations:create"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
            },
            suggested_knowledge=(
                "Room types and rates",
                "Facilities and timings",
                "Check-in and cancellation policy",
                "Directions",
            ),
        ),
        Template(
            key="salon_booking",
            name="Salon & Spa Booking",
            industry="salon",
            description="Books salon and spa services with the right stylist, answers price "
            "questions and handles changes.",
            defaults={
                "purpose": "Book, move and cancel salon and spa appointments, and answer "
                "questions about services and prices.",
                "greeting": "Hi, thanks for calling. Would you like to book an appointment?",
                "business_rules": [
                    "Ask which service, preferred stylist (if any), day and time, one at a time.",
                    "Confirm service, time and name before booking.",
                ],
                "tools": [
                    {"name": "get_hours"},
                    {"name": "get_appointment_slots", "scopes": ["appointments:read"]},
                    {"name": "book_appointment", "scopes": ["appointments:create"]},
                    {"name": "cancel_appointment", "scopes": ["appointments:cancel"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
            },
            suggested_knowledge=("Services and prices", "Stylists", "Cancellation policy"),
        ),
        Template(
            key="home_services_dispatcher",
            name="Home Services Dispatcher",
            industry="home_services",
            description="Takes service requests for plumbing, electrical, cleaning or repairs, "
            "collects the address and problem, and books a visit.",
            defaults={
                "purpose": "Take service requests, collect the problem and address, book a "
                "technician visit, and flag urgent jobs.",
                "greeting": "Hi, thanks for calling. What can we help you fix today?",
                "business_rules": [
                    "Collect the problem, full address, a callback number and a time window.",
                    "Gas leaks, sparks or flooding are urgent: tell the caller to stay safe "
                    "(for gas, leave the building and call the gas emergency line) and "
                    "transfer at once.",
                ],
                "escalation": {"triggers": _SENSITIVE},
                "tools": [
                    {"name": "get_hours"},
                    {"name": "get_appointment_slots", "scopes": ["appointments:read"]},
                    {"name": "book_appointment", "scopes": ["appointments:create"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
            },
            suggested_knowledge=("Services and visit charges", "Areas covered", "Warranty"),
        ),
        Template(
            key="automotive_service",
            name="Automotive Service Advisor",
            industry="automotive",
            description="Books car servicing and repairs, answers questions about service "
            "packages and gives status updates.",
            defaults={
                "purpose": "Book servicing and repair appointments, answer questions about "
                "service packages, and update customers on their vehicle.",
                "greeting": "Hi, thanks for calling the service centre. How can I help?",
                "personality": {"tone": "professional", "verbosity": "brief"},
                "business_rules": [
                    "Collect the car model, registration number, the problem and a preferred day.",
                    "Never quote a repair price that is not in the service price list.",
                ],
                "tools": [
                    {"name": "get_hours"},
                    {"name": "get_appointment_slots", "scopes": ["appointments:read"]},
                    {"name": "book_appointment", "scopes": ["appointments:create"]},
                    {"name": "get_order_status", "scopes": ["orders:read"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
            },
            suggested_knowledge=(
                "Service packages and prices",
                "Brands serviced",
                "Pick-up and drop policy",
            ),
        ),
        Template(
            key="retail_support",
            name="Retail Customer Support",
            industry="retail",
            description="Answers product, store and order questions, checks order status and "
            "explains returns.",
            defaults={
                "purpose": "Answer questions about products, store hours and policies, check "
                "order status, and explain returns and exchanges.",
                "greeting": "Hi, thanks for calling. How can I help you today?",
                "business_rules": [
                    "Ask for the order number before discussing an order.",
                    "Explain the returns policy exactly as written; never promise refunds "
                    "outside it.",
                ],
                "tools": [
                    {"name": "get_hours"},
                    {"name": "get_order_status", "scopes": ["orders:read"]},
                    *_MESSAGE_AND_TRANSFER,
                ],
            },
            suggested_knowledge=(
                "Product catalogue",
                "Returns and exchange policy",
                "Store locations and hours",
                "Delivery times",
            ),
        ),
    )
}


def get_template(key: str) -> Template | None:
    return TEMPLATES.get(key)


__all__ = ["TEMPLATES", "Template", "get_template"]
