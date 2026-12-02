"""Settings come from environment variables or a local settings.env file (never commit it)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_env = ROOT / "settings.env"
if _env.exists():
    for line in _env.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())

def get(name, default=None):
    return os.environ.get(name, default)

DB_PATH = get("LEADS_DB", str(ROOT / "data" / "leads.db"))
# "rules" runs fully offline (no API key); "llm" uses Claude for triage and grading.
BRAIN = get("BRAIN", "llm" if get("ANTHROPIC_API_KEY") else "rules")
TRIAGE_MODEL = get("TRIAGE_MODEL", "claude-haiku-5-5")
GRADER_MODEL = get("GRADER_MODEL", "claude-sonnet-5-5")
# "sim" fakes calls (replay/demo without Bolna); "bolna" places real calls.
CALLER = get("CALLER", "sim")
# Safety: in demo, only these numbers may ever be dialled (comma separated, digits only).
ALLOWED_NUMBERS = {n.strip() for n in get("ALLOWED_NUMBERS", "").split(",") if n.strip()}
CALL_WINDOW = tuple(int(x) for x in get("CALL_WINDOW", "10-20").split("-"))  # local hours [start, end)
MAX_DNP_ATTEMPTS = int(get("MAX_DNP_ATTEMPTS", "3"))
FOLLOW_UP_DAYS = {"purple": 2, "yellow": 3, "blue": 3, "dnp": 1}
# No pickup: off today's list, back on it this many hours later (a retry past bedtime simply waits for the morning).
DNP_RETRY_HOURS = float(get("DNP_RETRY_HOURS", "6"))
TRIAGE_REVIEW_BELOW = float(get("TRIAGE_REVIEW_BELOW", "0.6"))
