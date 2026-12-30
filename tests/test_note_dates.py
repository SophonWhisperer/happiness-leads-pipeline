"""Dates typed by hand in call notes: any letter case, across New Year, and typos never crash the board."""
import datetime as dt
import tempfile, unittest
from pathlib import Path
from unittest import mock

import app
from swarm import db, suggest

DEC30, JAN2 = dt.date(2026, 12, 30), dt.date(2027, 1, 2)


class NoteDates(unittest.TestCase):
    def test_any_letter_case(self):
        for note in ("Dec 29 3:45pm dnp", "dec 29 3:45pm dnp", "DEC 29 3:45PM DNP"):
            self.assertEqual(suggest.tries(note, DEC30), [(dt.date(2026, 12, 29), 15)])
            self.assertEqual(suggest.last_day(note, DEC30), "2026-12-29")
        self.assertEqual(suggest.last_day("dnp dec 29", DEC30), "2026-12-29")

    def test_across_new_year(self):
        self.assertEqual(suggest.tries("dnp jan 1", DEC30), [(dt.date(2027, 1, 1), None)])
        self.assertEqual(suggest.tries("dnp jan 1", JAN2), [(dt.date(2027, 1, 1), None)])
        self.assertEqual(suggest.tries("dnp Dec 30", JAN2), [(dt.date(2026, 12, 30), None)])
        self.assertEqual(suggest.last_day("dnp Dec 30", JAN2), "2026-12-30")

    def test_impossible_date_is_ignored(self):
        self.assertEqual(suggest.tries("dnp dec 32", DEC30), [(None, None)])
        self.assertIsNone(suggest.last_day("dnp dec 32", DEC30))

    def test_board_loads(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "x.db"
            db.init(path)
            lid, _ = db.add_lead("Asha", "+91 98450 00002", "course?", inquiry_at="2026-12-28T11:00:00", path=path)
            with db.conn(path) as c:
                c.execute("update leads set state='dnp', call_remarks='dec 29 3:45pm dnp' where id=?", (lid,))
            with mock.patch.dict(app.DBS, {"replay": path}), mock.patch.object(db, "CLOCK", dt.datetime(2026, 12, 30, 18)):
                lead = next(l for c in app.board("replay")["columns"] for l in c["leads"])
        self.assertEqual(lead["dnp_day"], "2026-12-29")


if __name__ == "__main__":
    unittest.main()
