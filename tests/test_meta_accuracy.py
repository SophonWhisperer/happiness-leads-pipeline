"""Every ad-performance number the app shows must equal what Meta reports, and be fresh.

Runs offline against a fake Meta (no token, no network):  python3 -m unittest discover tests
For a live check of your real account against Meta right now:  python3 scripts/check_meta.py
"""
import datetime as dt, json, os, tempfile, unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("META_TOKEN", "test-token")
os.environ.setdefault("META_AD_ACCOUNT", "123")

from swarm import ads_analysis, db, meta_ads  # noqa: E402

TODAY = dt.date.today()
D = [(TODAY - dt.timedelta(days=n)).isoformat() for n in (2, 1, 0)]
CONV = meta_ads.CONV

def act(n):
    return [{"action_type": CONV, "value": str(n)}, {"action_type": "link_click", "value": "99"}]

# Meta's numbers, as the API returns them (strings, paise in spend). Ad 3 is deleted: Meta only
# returns it when the request asks for deleted ads, but its spend is in the account total.
AD_ROWS = [
    {"ad_id": "1", "ad_name": "Statistics Ad", "adset_name": "S", "campaign_name": "C", "date_start": D[0], "spend": "201.37", "impressions": "5000", "reach": "4000", "clicks": "60", "frequency": "1.25", "actions": act(6)},
    {"ad_id": "1", "ad_name": "Statistics Ad", "adset_name": "S", "campaign_name": "C", "date_start": D[1], "spend": "250.10", "impressions": "6000", "reach": "4500", "clicks": "66", "frequency": "1.33", "actions": act(7)},
    {"ad_id": "1", "ad_name": "Statistics Ad", "adset_name": "S", "campaign_name": "C", "date_start": D[2], "spend": "120.05", "impressions": "2500", "reach": "2400", "clicks": "20", "frequency": "1.04", "actions": act(2)},
    {"ad_id": "2", "ad_name": "Pieces of Mind Ad", "adset_name": "S", "campaign_name": "C", "date_start": D[0], "spend": "40.12", "impressions": "900", "reach": "850", "clicks": "9", "frequency": "1.06", "actions": act(2)},
    {"ad_id": "2", "ad_name": "Pieces of Mind Ad", "adset_name": "S", "campaign_name": "C", "date_start": D[1], "spend": "35.49", "impressions": "800", "reach": "790", "clicks": "7", "frequency": "1.01", "actions": act(1)},
]
DELETED_ROWS = [
    {"ad_id": "3", "ad_name": "MissNepal Video Ad", "adset_name": "S", "campaign_name": "C", "date_start": D[0], "spend": "88.88", "impressions": "1500", "reach": "1400", "clicks": "12", "frequency": "1.07", "actions": act(3)},
]
STATUS = {"1": "ACTIVE", "2": "ACTIVE", "3": "DELETED"}

class FakeMeta:
    """Answers the Graph API calls the app makes, from the rows above."""
    def __init__(self, ad_rows=AD_ROWS, deleted=DELETED_ROWS, extra_account_spend=0.0):
        self.ad_rows, self.deleted, self.extra = ad_rows, deleted, extra_account_spend
        self.calls = []

    def __call__(self, url, params=None):
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        q.update(params or {})
        path = urlparse(url).path
        self.calls.append((path, q))
        if path.endswith("/insights"):
            wants_deleted = "DELETED" in q.get("filtering", "")
            rows = self.ad_rows + (self.deleted if wants_deleted else [])
            if q.get("level") == "account":
                out = {}
                for r in self.ad_rows + self.deleted:
                    a = out.setdefault(r["date_start"], {"date_start": r["date_start"], "spend": 0.0, "impressions": 0, "clicks": 0, "n": 0})
                    a["spend"] += float(r["spend"]); a["impressions"] += int(r["impressions"]); a["clicks"] += int(r["clicks"])
                    a["n"] += meta_ads._conv(r)
                if self.extra:
                    out[D[0]]["spend"] += self.extra
                return {"data": [{**a, "spend": f"{a['spend']:.2f}", "actions": act(a.pop("n"))} for a in out.values()]}
            if q.get("breakdowns") == "age,gender":
                return {"data": [{**r, "age": "25-34", "gender": "female"} for r in rows]}
            if q.get("breakdowns") or "quality_ranking" in q.get("fields", ""):
                return {"data": []}
            return {"data": rows}
        if path.endswith("/adsets") or path.endswith("/activities"):
            return {"data": []}
        ad_id = path.rsplit("/", 1)[-1]
        return {"name": "x", "effective_status": STATUS.get(ad_id, "ACTIVE"), "creative": {}}

def meta_total(rows, key, ad=None):
    return sum(float(r[key]) for r in rows if ad is None or r["ad_id"] == ad)

class MetaAccuracy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "t.db")
        db.init(self.path)
        meta_ads._FAIL.update(at=None, error=None)

    def tearDown(self):
        self.tmp.cleanup()

    def sync(self, fake=None):
        fake = fake or FakeMeta()
        with mock.patch.object(meta_ads, "_get", fake):
            meta_ads.sync(since=D[0], path=self.path)
        return fake

    def analyse(self):
        return ads_analysis.analyse(self.path, today=TODAY.isoformat())

    # --- what is asked of Meta ---------------------------------------------------------------
    def test_asks_meta_for_deleted_and_archived_ads(self):
        fake = self.sync()
        ad_level = [q for p, q in fake.calls if p.endswith("/insights") and q.get("level") == "ad"]
        self.assertTrue(ad_level)
        for q in ad_level:
            for s in ("DELETED", "ARCHIVED", "PAUSED", "ACTIVE"):
                self.assertIn(s, q["filtering"])

    def test_asks_meta_up_to_today(self):
        fake = self.sync()
        rng = json.loads(next(q for p, q in fake.calls if p.endswith("/insights"))["time_range"])
        self.assertEqual(rng["until"], TODAY.isoformat())

    # --- spend --------------------------------------------------------------------------------
    def test_total_spend_equals_meta_account_total(self):
        self.sync()
        m = self.analyse()["summary"]
        meta = meta_total(AD_ROWS + DELETED_ROWS, "spend")
        self.assertEqual(m["spend"], round(meta))
        self.assertAlmostEqual(m["account_spend"], meta, places=2)
        self.assertAlmostEqual(m["spend_gap"], 0, places=2)

    def test_deleted_ad_spend_is_counted(self):
        self.sync()
        ads = {a["name"]: a for a in self.analyse()["ads"]}
        self.assertEqual(ads["MissNepal Video Ad"]["spend"], round(meta_total(DELETED_ROWS, "spend")))
        self.assertEqual(ads["MissNepal Video Ad"]["status"], "DELETED")

    def test_spend_per_ad_equals_meta(self):
        self.sync()
        for a in self.analyse()["ads"]:
            self.assertEqual(a["spend"], round(meta_total(AD_ROWS + DELETED_ROWS, "spend", a["ad_id"])), a["name"])

    def test_spend_per_day_equals_meta(self):
        self.sync()
        days = {d["day"]: d for d in self.analyse()["days"]}
        for day in D:
            meta = sum(float(r["spend"]) for r in AD_ROWS + DELETED_ROWS if r["date_start"] == day)
            self.assertEqual(days[day]["spend"], round(meta), day)

    def test_missing_spend_is_flagged(self):
        self.sync(FakeMeta(extra_account_spend=150.0))  # Meta's account total has spend no ad row explains
        m = self.analyse()["summary"]
        self.assertAlmostEqual(m["spend_gap"], 150.0, places=2)

    def test_spend_range_is_shown(self):
        self.sync()
        m = self.analyse()["summary"]
        self.assertEqual((m["spend_from"], m["spend_to"]), (D[0], D[2]))

    # --- delivery numbers ----------------------------------------------------------------------
    def test_impressions_clicks_chats_ctr_per_chat_frequency(self):
        self.sync()
        rows = AD_ROWS + DELETED_ROWS
        for a in self.analyse()["ads"]:
            mine = [r for r in rows if r["ad_id"] == a["ad_id"]]
            impr = sum(int(r["impressions"]) for r in mine)
            clicks = sum(int(r["clicks"]) for r in mine)
            chats = sum(meta_ads._conv(r) for r in mine)
            spend = sum(float(r["spend"]) for r in mine)
            freq = sum(float(r["frequency"]) * int(r["impressions"]) for r in mine) / impr
            self.assertEqual(a["impressions"], impr, a["name"])
            self.assertEqual(a["clicks"], clicks, a["name"])
            self.assertEqual(a["conversations"], chats, a["name"])
            self.assertEqual(a["ctr"], round(100 * clicks / impr, 2), a["name"])
            self.assertEqual(a["cost_per_conv"], round(spend / chats), a["name"])
            self.assertEqual(a["frequency"], round(freq, 2), a["name"])

    def test_chats_count_only_whatsapp_conversations(self):
        self.sync()
        m = self.analyse()["summary"]
        self.assertEqual(m["conversations"], sum(meta_ads._conv(r) for r in AD_ROWS + DELETED_ROWS))
        self.assertEqual(m["cost_per_conv"], round(meta_total(AD_ROWS + DELETED_ROWS, "spend") / m["conversations"]))

    def test_resync_replaces_old_numbers(self):
        self.sync()
        newer = [dict(r, spend="1.00") for r in AD_ROWS]
        self.sync(FakeMeta(ad_rows=newer, deleted=[]))
        m = self.analyse()["summary"]
        self.assertEqual(m["spend"], round(len(newer) * 1.0))
        self.assertEqual({a["name"] for a in self.analyse()["ads"]}, {"Statistics Ad", "Pieces of Mind Ad"})

    # --- freshness -----------------------------------------------------------------------------
    def test_pulls_again_when_older_than_10_minutes(self):
        self.sync()
        with db.conn(self.path) as c:
            c.execute("update meta_sync set at=?", ((dt.datetime.now() - dt.timedelta(minutes=11)).isoformat(timespec="seconds"),))
        fake = FakeMeta()
        with mock.patch.object(meta_ads, "_get", fake):
            self.assertIsNone(meta_ads.ensure_fresh(self.path))
        self.assertTrue(fake.calls, "should have pulled from Meta again")

    def test_does_not_pull_when_fresh(self):
        self.sync()
        fake = FakeMeta()
        with mock.patch.object(meta_ads, "_get", fake):
            self.assertIsNone(meta_ads.ensure_fresh(self.path))
        self.assertFalse(fake.calls)

    def test_failed_pull_says_how_old_the_numbers_are(self):
        self.sync()
        with db.conn(self.path) as c:
            c.execute("update meta_sync set at='2026-12-01T18:00:19'")
        def blocked(url, params=None):
            raise meta_ads.AdsError(meta_ads.explain({"code": 200, "error_subcode": 5258005, "message": "API access blocked."}))
        with mock.patch.object(meta_ads, "_get", blocked):
            msg = meta_ads.ensure_fresh(self.path)
        self.assertIn("blocked", msg)
        self.assertIn("Dec 1", msg)
        self.assertIn("5258005", msg)

if __name__ == "__main__":
    unittest.main()


class SharedAccountFake(FakeMeta):
    """One ad account, two campaigns: 10 holds ad 1 (program A), 20 holds ads 2 and 3 (program B)."""
    CAMP = {"1": "10", "2": "20", "3": "20"}

    def __call__(self, url, params=None):
        path = urlparse(url).path
        q = dict(params or {})
        if path.endswith("/campaigns"):
            self.calls.append((path, q))
            return {"data": [{"id": "10", "name": "A camp"}, {"id": "20", "name": "B camp"}]}
        want = None
        for f in json.loads(q.get("filtering") or "[]"):
            if f["field"] == "campaign.id":
                want = set(f["value"])
        if path.endswith("/insights") and q.get("level") == "campaign":
            self.calls.append((path, q))
            rows = [r for r in self.ad_rows + self.deleted if self.CAMP[r["ad_id"]] in want]
            return {"data": [{**r, "campaign_id": self.CAMP[r["ad_id"]]} for r in rows]}
        out = super().__call__(url, params)
        if want is not None and isinstance(out, dict) and isinstance(out.get("data"), list):
            out["data"] = [r for r in out["data"] if "ad_id" not in r or self.CAMP[r["ad_id"]] in want]
        return out


class SharedAdAccount(unittest.TestCase):
    """Several programs on one ad account: each only sees its own campaigns' ads and spend."""
    def setUp(self):
        from swarm import programs
        self.tmp = tempfile.TemporaryDirectory()
        self.a, self.b = (os.path.join(self.tmp.name, n) for n in ("a.db", "b.db"))
        for p in (self.a, self.b):
            db.init(p)
        self.c = os.path.join(self.tmp.name, "c.db")
        db.init(self.c)
        progs = [{"id": "a", "path": self.a, "campaigns": ["10"], "starts_on": "2026-12-03"},
                 {"id": "b", "path": self.b, "campaigns": [], "starts_on": "2026-12-17"},
                 {"id": "c", "path": self.c, "campaigns": [], "starts_on": "2026-11-01"}]
        self.patches = [mock.patch.object(programs, "every", lambda: progs),
                        mock.patch.object(programs, "ad_account", lambda path=None: "123"),
                        mock.patch.object(programs, "DATA", __import__("pathlib").Path(self.tmp.name))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def spend(self, path):
        with mock.patch.object(meta_ads, "_get", SharedAccountFake()):
            meta_ads.sync(since=D[0], path=path)
        with db.conn(path) as c:
            return (round(c.execute("select sum(spend) from ad_daily").fetchone()[0], 2),
                    round(c.execute("select sum(spend) from account_daily").fetchone()[0], 2),
                    {r[0] for r in c.execute("select ad_id from ads")})

    def test_ticked_campaign_only(self):
        ads, total, ids = self.spend(self.a)
        self.assertEqual(ids, {"1"})
        self.assertAlmostEqual(ads, round(meta_total(AD_ROWS, "spend", "1"), 2))
        self.assertAlmostEqual(total, ads)

    def test_untick_program_gets_the_rest(self):
        ads, total, ids = self.spend(self.b)
        self.assertEqual(ids, {"2", "3"})
        want = round(meta_total(AD_ROWS, "spend", "2") + meta_total(DELETED_ROWS, "spend"), 2)
        self.assertAlmostEqual(ads, want)
        self.assertAlmostEqual(total, want)

    def test_older_untick_program_gets_nothing(self):
        with mock.patch.object(meta_ads, "_get", SharedAccountFake()):
            with self.assertRaises(meta_ads.AdsError):
                meta_ads.sync(since=D[0], path=self.c)
        with db.conn(self.c) as c:
            self.assertEqual(c.execute("select count(*) from ad_daily").fetchone()[0], 0)
