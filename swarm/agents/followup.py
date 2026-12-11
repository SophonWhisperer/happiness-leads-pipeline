"""Follow-up agent: day 2-3 nudges, DNP retries, registration link, repeater info.

Outside WhatsApp's 24-hour window only approved templates can be sent, so each message here maps
to a template name. In sim mode messages are written to the events log instead of being sent.
"""
from .. import config, db, programs
from ..whatsapp import send_template

TEMPLATES = {
    "purple":   ("hp_register_link", "Registration link for {dates} ({batch} batch)"),
    "yellow":   ("hp_gentle_nudge", "Short note on what people get from the program, and the link"),
    "blue":     ("hp_other_dates", "Next dates that match what they asked for"),
    "dnp":      ("hp_missed_call", "We tried calling; reply with a good time"),
    "repeater": ("hp_followup_sessions", "Weekend follow-up sessions and monthly reconnect"),
}

def run(lead, kind):
    name, summary = TEMPLATES[kind]
    batch = lead["batch"] or "your"
    send_template(lead, name, {"name": lead["name"] or "", "batch": batch})
    return summary.format(dates=programs.facts()["dates"] or "the program", batch=batch)
