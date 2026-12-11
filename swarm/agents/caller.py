"""Caller agent: places the AI qualification call.

sim   = no phone call; uses a scripted transcript (replay of past leads, or a demo script).
bolna = real call through Bolna. Results come back on the /webhooks/bolna endpoint.
Hard guardrails live here, not in the prompt: consent, calling hours, and the demo allowlist.
"""
import json, datetime as dt, urllib.request
from .. import config, db, net, programs

def opening():
    return ("Namaste, main Art of Living ki taraf se ek AI assistant bol rahi hoon. "
            f"Aapne WhatsApp pe {programs.facts()['course']} ke baare mein poocha tha. "
            "Kya abhi do minute baat kar sakte hain? Aap kabhi bhi kisi volunteer se baat karne ko keh sakte hain.")

def in_call_window(at=None):
    h = (at or db.now_dt()).hour
    return config.CALL_WINDOW[0] <= h < config.CALL_WINDOW[1]

def allowed(lead):
    if config.CALLER == "sim":
        return True, ""
    if not lead["consent"]:
        return False, "no consent to call yet"
    if config.ALLOWED_NUMBERS and db.norm_phone(lead["phone"]) not in {db.norm_phone(n) for n in config.ALLOWED_NUMBERS}:
        return False, "number not on demo allowlist"
    if not config.ALLOWED_NUMBERS:
        return False, "ALLOWED_NUMBERS is empty; refusing to dial anyone"
    return True, ""

def start(lead, script=None):
    """Move to calling and kick off the call. Returns a call id."""
    ok, why = allowed(lead)
    if not ok:
        return None, why
    db.move(lead["id"], "calling", "caller", {"mode": config.CALLER}, attempts=lead["attempts"] + 1)
    if config.CALLER == "sim":
        return "sim", ""
    # Bolna's outbound call API. Check field names against https://docs.bolna.ai before the demo.
    body = json.dumps({"agent_id": config.get("BOLNA_AGENT_ID"),
                       "recipient_phone_number": "+91" + db.norm_phone(lead["phone"]),
                       "user_data": {"lead_id": lead["id"], "name": lead["name"] or ""}}).encode()
    req = urllib.request.Request("https://api.bolna.ai/call", data=body, method="POST", headers={
        "Authorization": f"Bearer {config.get('BOLNA_API_KEY')}", "Content-Type": "application/json"})
    with net.urlopen(req, timeout=20) as r:
        return json.loads(r.read()).get("execution_id", "bolna"), ""
