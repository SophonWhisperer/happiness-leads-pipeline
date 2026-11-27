"""Triage: the only pre-call check left is duplicates. Aparna's data showed that spam and invalid
numbers can't be told apart from real leads before the call (they send the same default ad reply,
and every number is well-formed), so the Grader marks them unqualified after the call instead."""
from .. import db

def run(lead):
    dup = db.possible_duplicate(lead)
    if dup:
        return db.move(lead["id"], "duplicate", "triage", {"of": dup}, reason=f"same name as lead {dup}")
    db.move(lead["id"], "screened", "triage", {"check": "not a duplicate"})
