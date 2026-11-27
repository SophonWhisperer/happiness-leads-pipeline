"""WhatsApp Cloud API: parse inbound webhooks, send messages. Sim mode only logs."""
import json, urllib.request
from . import config, db

def parse_webhook(payload):
    """Yield (name, phone, text, ad_id) from a Meta webhook body.
    Click-to-WhatsApp ads put the ad id in message.referral.source_id, which is what lets the
    Campaign agent join lead grades back to the ad that produced them."""
    for entry in payload.get("entry", []):
        for ch in entry.get("changes", []):
            v = ch.get("value", {})
            names = {c["wa_id"]: c.get("profile", {}).get("name") for c in v.get("contacts", [])}
            for m in v.get("messages", []):
                text = (m.get("text") or {}).get("body") or (m.get("button") or {}).get("text") or ""
                ref = m.get("referral") or {}
                yield names.get(m["from"]), m["from"], text, ref.get("source_id")

def send_template(lead, template, params):
    token, phone_id = config.get("WA_TOKEN"), config.get("WA_PHONE_ID")
    detail = {"template": template, "params": params}
    if config.get("WA_MODE", "sim") == "sim" or not token:
        with db.conn() as c:
            db.log(c, lead["id"], "whatsapp", lead["state"], lead["state"], {"sent(sim)": detail})
        return
    body = {"messaging_product": "whatsapp", "to": "91" + db.norm_phone(lead["phone"]), "type": "template",
            "template": {"name": template, "language": {"code": "en"},
                         "components": [{"type": "body", "parameters": [
                             {"type": "text", "text": str(v)} for v in params.values()]}]}}
    req = urllib.request.Request(f"https://graph.facebook.com/v21.0/{phone_id}/messages",
                                 data=json.dumps(body).encode(), method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=20).read()
    with db.conn() as c:
        db.log(c, lead["id"], "whatsapp", lead["state"], lead["state"], {"sent": detail})
