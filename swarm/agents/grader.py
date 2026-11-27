"""Grader agent: turn a call transcript into Aparna's colour code, with a one-line reason."""
import re
from .. import config
from ..llm import ask_json

# Rubric taken from the READ ME tab of the "ArtofLiving OMBW Dec 3-6" sheet.
RUBRIC = """You grade a qualification call for the online Art of Living Happiness Program
(Dec 3-6; morning or evening batch, both 6:30-8:30; donation Rs 3000). Use the caller's colour codes:
purple = high confidence they will join. Remarks start with "Will do".
yellow = interested but unclear. Remarks start with "Okay", or "Okay-Okay" if weaker.
blue   = interested, but another date or format works better (other dates, in-person, a city).
repeater = already did the program and mainly wants follow-up sessions or info.
low    = not interested, wants a free program, no time, refused to talk, said they'll call back.
spam   = invalid number, bot, wrong person.
dnp    = did not pick up.
Fee worries, scepticism about online, or "will think about it" are yellow, not purple.
Return JSON {"verdict":"purple|yellow|blue|repeater|low|spam|dnp","batch":"Morning|Evening|",
"remarks":"short remark in the caller's style","reason":"one line"}."""

def rules_grade(text):
    """Offline baseline that reads the caller's own remark conventions. Used for replay and as a
    floor the LLM grader has to beat in the eval."""
    t = (text or "").strip().lower()
    batch = "Morning" if "morning" in t else "Evening" if "evening" in t else ""
    def out(v, why):
        return {"verdict": v, "batch": batch, "remarks": text, "reason": why}
    if not t or t.startswith("dnp"):
        return out("dnp", "did not pick up")
    if re.search(r"\b(spam|invalid number|duplicate)\b", t):
        return out("spam", "invalid or spam")
    if re.search(r"\b(free program|uninterested|not interested|doesn't want|cant spend|can't spend|disconnected|call back\b)", t):
        return out("low", "not interested or unreachable")
    if re.search(r"\b(repeater|done the (course|program)|did hp)\b", t) and "will do" not in t:
        return out("repeater", "past participant")
    if re.match(r"(he |she )?will do", t):
        if re.search(r"(instead|in person|in-person|\d+\s*-\s*\d+ dec|ashram)", t):
            return out("blue", "will do, but a different date or format")
        return out("purple", "remark starts with Will do")
    if re.match(r"o(k|kay)\b", t):
        return out("yellow", "remark starts with Okay")
    if "interested" in t:
        return out("yellow", "interested, unclear commitment")
    return out("low", "no clear interest")

def grade(transcript):
    if config.BRAIN == "rules":
        return rules_grade(transcript)
    return ask_json(RUBRIC, transcript, model=config.GRADER_MODEL)
