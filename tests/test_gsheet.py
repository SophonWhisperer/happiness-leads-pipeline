"""Google Sheet sync: export adds rows only, the sheet wins on read-back, app changes reach the lead's row."""
import re, tempfile, unittest
from pathlib import Path
from unittest import mock

import app
from swarm import db, programs, gsheet

URL = "https://docs.google.com/spreadsheets/d/1_fakeSheetIdForTests_abcdefghij/edit?gid=0#gid=0"


class FakeSheet:
    """Just enough of a gspread worksheet: a grid of strings."""
    id = 0

    def __init__(self, rows=None):
        self.rows = [list(r) for r in (rows or [])]
        self.spreadsheet = mock.Mock()

    def get_all_values(self):
        w = max((len(r) for r in self.rows), default=0)
        return [r + [""] * (w - len(r)) for r in self.rows]

    def update(self, values, range_name):
        r, c = self._at(range_name)
        for i, row in enumerate(values):
            for j, v in enumerate(row):
                self._set(r + i, c + j, v)

    def append_rows(self, values, **k):
        self.rows += [list(v) for v in values]

    def insert_rows(self, values, row=1, **k):
        self.rows[row - 1:row - 1] = [list(v) for v in values]

    def batch_update(self, data, **k):
        for d in data:
            self.update(d["values"], d["range"])

    def _at(self, a1):
        m = re.fullmatch(r"([A-Z]+)(\d+)", a1)
        c = 0
        for ch in m.group(1):
            c = c * 26 + ord(ch) - 64
        return int(m.group(2)) - 1, c - 1

    def _set(self, r, c, v):
        while len(self.rows) <= r:
            self.rows.append([])
        row = self.rows[r]
        row += [""] * (c + 1 - len(row))
        row[c] = v

    def col(self, name):
        return self.rows[0].index(name)

    def by_phone(self, phone):
        i = self.col("Phone")
        return next(r for r in self.rows[1:] if r[i] == phone)


class SheetSync(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [mock.patch.object(programs, "DATA", d), mock.patch.object(programs, "FILE", d / "programs.json"),
                        mock.patch.object(app, "meta_spend_until", lambda *a, **k: None),
                        mock.patch.object(app, "_enqueue", lambda *a, **k: None),
                        mock.patch.object(app, "PEOPLE", d / "people.json")]
        for p in self.patches:
            p.start()
        self.p = programs.save({"name": "OMBW Dec 31 - Jan 3", "sheet": URL})
        db.init(self.p["path"])
        self.ws = FakeSheet()
        self.open = mock.patch.object(gsheet, "_open", lambda p: self.ws)
        self.open.start()
        self.ctx = programs.using(self.p["id"])
        self.ctx.__enter__()
        self.a, _ = db.add_lead("Asha", "+91 98450 00002", "course?", inquiry_at="2026-12-18T11:00:00")
        self.b, _ = db.add_lead("Ravi", "98450 00003", "details pls", inquiry_at="2026-12-18T12:00:00")
        db.move(self.a, "screened", "t")
        db.move(self.a, "ready_to_call", "t")

    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        self.open.stop()
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_sheet_link_is_a_program_setting(self):
        self.assertEqual(gsheet.sheet_ref(programs.get(self.p["id"])["sheet"]), ("1_fakeSheetIdForTests_abcdefghij", 0))
        with self.assertRaises(ValueError):
            programs.save({"id": self.p["id"], "sheet": "not a link"})

    def test_export_writes_header_and_every_lead_once(self):
        r = gsheet.push_new(self.p)
        self.assertEqual(r["added"], 2)
        self.assertEqual(self.ws.rows[0][:len(gsheet.HEADER)], gsheet.HEADER)
        self.assertEqual(self.ws.by_phone("9845000002")[self.ws.col("Status")], "To call")
        self.assertEqual(gsheet.push_new(self.p)["added"], 0)
        self.assertEqual(len(self.ws.rows), 3)
        self.assertEqual([r[0] for r in self.ws.rows[1:]], ["9845000003", "9845000002"])  # newest first

    def test_sync_adds_only_new_numbers_and_never_edits_rows(self):
        gsheet.push_new(self.p)
        self.ws.by_phone("9845000002")[self.ws.col("Notes")] = "Will do - morning (Meera)"
        self.ws.rows[0].append("Caller")  # a collaborator's own column
        before = [list(r) for r in self.ws.rows]
        db.add_lead("Kiran", "98450 00004", "hi", inquiry_at="2026-12-19T09:00:00")
        r = gsheet.push_new(self.p)
        self.assertEqual(r["added"], 1)
        self.assertEqual(self.ws.rows[1][self.ws.col("Phone")], "9845000004")  # newest on top
        self.assertEqual(self.ws.rows[0], before[0])
        self.assertEqual(self.ws.rows[2:], before[1:])  # existing rows untouched, just moved down

    def test_deleted_row_is_not_added_back(self):
        gsheet.push_new(self.p)
        del self.ws.rows[2]
        self.assertEqual(gsheet.push_new(self.p)["added"], 0)

    def test_number_already_in_sheet_is_not_duplicated(self):
        self.ws.rows = [["Phone", "Name"], ["+91 98450 00002", "Asha"]]
        self.assertEqual(gsheet.push_new(self.p)["added"], 1)

    def test_existing_headers_with_other_names_are_used(self):
        self.ws.rows = [["S.No", "Contact Name", "Mobile Number", "Remarks", "Colour"]]
        self.assertEqual(gsheet.pull(self.p)["changed"], 0)  # no error before the first export
        self.assertEqual(gsheet.push_new(self.p)["added"], 2)
        h = self.ws.rows[0]
        self.assertEqual(h[:5], ["S.No", "Contact Name", "Mobile Number", "Remarks", "Colour"])
        self.assertNotIn("Phone", h)
        self.assertNotIn("Notes", h)
        row = next(r for r in self.ws.rows[1:] if r[2] == "9845000002")
        self.assertEqual((row[1], row[4]), ("Asha", "To call"))
        self.assertIn("Volunteer owner", h)
        row[4] = "High Intent"
        gsheet.pull(self.p)
        self.assertEqual(db.get(self.a)["verdict"], "purple")

    def test_sheet_wins_on_read_back(self):
        gsheet.push_new(self.p)
        row = self.ws.by_phone("9845000002")
        row[self.ws.col("Status")] = "High Intent"
        row[self.ws.col("Notes")] = "Will do - evening || Dec 20"
        row[self.ws.col("Batch")] = "6:30-8:30pm"
        self.ws.by_phone("9845000003")[self.ws.col("Status")] = "not a lead"
        r = gsheet.pull(self.p)
        self.assertEqual(r["changed"], 2)
        a, b = db.get(self.a), db.get(self.b)
        self.assertEqual((a["state"], a["verdict"], a["call_remarks"], a["batch"]),
                         ("follow_up", "purple", "Will do - evening || Dec 20", "6:30-8:30pm"))
        self.assertEqual(b["state"], "not_lead")
        self.assertIn("9845000003", programs.not_leads())
        self.assertEqual(gsheet.pull(self.p)["changed"], 0)  # nothing new: no churn in the log

    def test_row_typed_into_sheet_becomes_a_lead(self):
        gsheet.push_new(self.p)
        row = [""] * len(self.ws.rows[0])
        row[self.ws.col("Phone")], row[self.ws.col("Name")], row[self.ws.col("Status")] = "9845000009", "Neha", "Mid Intent"
        self.ws.append_rows([row])
        r = gsheet.pull(self.p)
        self.assertEqual(r["added"], 1)
        with db.conn(self.p["path"]) as c:
            l = c.execute("select * from leads where phone='9845000009'").fetchone()
        self.assertEqual((l["name"], l["verdict"], l["state"]), ("Neha", "yellow", "follow_up"))
        self.assertEqual(gsheet.push_new(self.p)["added"], 0)

    def test_unknown_status_is_reported_not_applied(self):
        gsheet.push_new(self.p)
        self.ws.by_phone("9845000002")[self.ws.col("Status")] = "maybe??"
        r = gsheet.pull(self.p)
        self.assertEqual(r["unknown_status"], ["maybe??"])
        self.assertEqual(db.get(self.a)["state"], "ready_to_call")

    def test_call_logged_in_app_is_written_to_the_lead_row(self):
        gsheet.push_new(self.p)
        other = list(self.ws.by_phone("9845000003"))
        out = app.to_sheet("live", self.a, app.record_call(self.a, "Will do - morning", "purple", "Morning"))
        self.assertNotIn("sheet_error", out)
        row = self.ws.by_phone("9845000002")
        self.assertEqual(row[self.ws.col("Status")], "High Intent")
        self.assertTrue(row[self.ws.col("Notes")].startswith("Will do - morning"))
        self.assertEqual(row[self.ws.col("Batch")], "Morning")
        self.assertEqual(self.ws.by_phone("9845000003"), other)
        gsheet.pull(self.p)  # reading back right after doesn't undo it
        self.assertEqual(db.get(self.a)["verdict"], "purple")

    def test_volunteer_owner_goes_both_ways(self):
        gsheet.push_new(self.p)
        self.ws.by_phone("9845000002")[self.ws.col("Volunteer owner")] = "Meera"
        gsheet.pull(self.p)
        self.assertEqual(db.get(self.a)["claimed_by"], "Meera")
        out = app.to_sheet("live", self.b, app.claim("live", self.b, "Aparna", to="Ravi K"))
        self.assertEqual(out["claimed_by"], "Ravi K")
        self.assertEqual(self.ws.by_phone("9845000003")[self.ws.col("Volunteer owner")], "Ravi K")
        self.assertIn("Ravi K", app.people())

    def test_program_without_sheet_is_untouched(self):
        with programs.using("offline-dec-17-20"):
            db.init()
            lid, _ = db.add_lead("X", "98450 00005", "hi")
            self.assertEqual(app.to_sheet("live", lid, {"state": "x"}), {"state": "x"})
            self.assertIsNone(app.sheet_state())
            self.assertIn("error", app.sync_sheet())
        self.assertEqual(self.ws.rows, [])


if __name__ == "__main__":
    unittest.main()
