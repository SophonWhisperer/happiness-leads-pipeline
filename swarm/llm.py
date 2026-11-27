"""One helper: ask Claude for a JSON answer. Only used at judgment points, never for routing."""
import json, re
from . import config

_client = None

def ask_json(system, user, model, max_tokens=400):
    global _client
    if _client is None:
        import anthropic  # imported lazily so offline mode needs no SDK
        _client = anthropic.Anthropic(api_key=config.get("ANTHROPIC_API_KEY"))
    msg = _client.messages.create(
        model=model, max_tokens=max_tokens, system=system + "\nReply with JSON only.",
        messages=[{"role": "user", "content": user}],
    )
    text = "".join(b.text for b in msg.content if b.type == "text")
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError(f"no JSON in model reply: {text[:200]}")
    return json.loads(m.group(0))
