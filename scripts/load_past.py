"""Load the 99 past leads (with their final colour) into the live database. Safe to re-run."""
import sys, json
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from swarm import db

db.init()
src = ROOT / "data" / "past_leads.json"
if not src.exists():
    src = ROOT / "data" / "sample_leads.json"
n = sum(1 for l in json.loads(src.read_text()) if db.import_lead(l))
print(f"imported {n} new past leads into {db.config.DB_PATH}")
