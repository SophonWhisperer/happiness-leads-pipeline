"""'Not a lead': hidden from counts, skipped by Fetch in every program, and undoable."""
import tempfile, unittest
from pathlib import Path
from unittest import mock

import app
from swarm import db, programs, wa_desktop


class NotALead(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.patches = [mock.patch.object(programs, "DATA", d), mock.patch.object(programs, "FILE", d / "programs.json"),
                        mock.patch.object(app, "meta_spend_until", lambda *a, **k: None),
                        mock.patch.object(app, "_enqueue", lambda *a, **k: None)]
        for p in self.patches:
            p.start()
        for p in programs.every():
            db.init(p["path"])
        self.ctx = programs.using("offline-dec-17-20")
        self.ctx.__enter__()
        self.friend, _ = db.add_lead("Friend", "+91 98450 00001", "hi", inquiry_at="2026-12-11T10:00:00")
        self.real, _ = db.add_lead("Asha", "+91 98450 00002", "course?", inquiry_at="2026-12-11T11:00:00")

    def tearDown(self):
        self.ctx.__exit__(None, None, None)
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_hidden_from_counts_and_undo(self):
        self.assertEqual(app.board("live")["metrics"]["leads"], 2)
        app.move_lead("live", self.friend, "Not a lead")
        b = app.board("live")
        self.assertEqual(b["metrics"]["leads"], 1)
        nl = next(c for c in b["columns"] if c["title"] == "Not a lead")
        self.assertEqual([l["id"] for l in nl["leads"]], [self.friend])
        self.assertIn("9845000001", programs.not_leads())
        self.assertEqual(programs.summary()["programs"][1]["leads"], 1)
        app.move_lead("live", self.friend, "New")
        self.assertEqual(app.board("live")["metrics"]["leads"], 2)
        self.assertNotIn("9845000001", programs.not_leads())

    def test_fetch_skips_in_every_program(self):
        app.record_call(self.friend, "", "not_lead")
        self.assertEqual(db.get(self.friend)["state"], "not_lead")
        chats = [{"phone": "9845000001", "lid": "", "name": "Friend", "message": "hey", "at": "2026-12-12T09:00:00"},
                 {"phone": "9845000003", "lid": "", "name": "New", "message": "course?", "at": "2026-12-12T09:00:00"}]
        with mock.patch.object(wa_desktop, "new_inquiries", lambda *a, **k: [dict(c) for c in chats]):
            with programs.using("ombw-dec-3-6"):
                r = app.fetch_whatsapp()
        self.assertEqual(r["not_leads"], 1)
        self.assertEqual([a["name"] for a in r["added"]], ["New"])


if __name__ == "__main__":
    unittest.main()
