#!/bin/sh
# One command for the demo: set up, load leads, open the app at http://localhost:8000
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
if [ -n "$1" ]; then python scripts/import_sheet.py "$1"; fi   # optional: path to the sheet's .xlsx export
python scripts/load_past.py
BRAIN=${BRAIN:-rules} python scripts/eval_grader.py > /dev/null || true
(sleep 1.5 && open http://localhost:8000 2>/dev/null || true) &
python app.py
