import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, FIX

st = load("trader-tax", "steuer")
etoro = load("trader-etoro", "etoro")

FX = os.path.join(FIX, "trader-tax-de", "eurusd.json")
EX = os.path.join(FIX, "trader-etoro")
TODAY = "2026-11-13"
DC = st.de_config({})


def quiet(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv)
    return code, out.getvalue(), err.getvalue()


def fx():
    with open(FX) as fh:
        return st.Fx({"rates": st.parse_candles(json.load(fh))})


def sale(pot, taxable, gain=None):
    return {"pot": pot, "taxable_eur": taxable, "gain_eur": taxable if gain is None else gain}


class Rules(unittest.TestCase):
    def test_flat_tax_soli_and_church_tax(self):
        self.assertEqual(st.tax_of(1000, 0), {"abgeltungsteuer": 250.0, "soli": 13.75, "kirchensteuer": 0.0,
                                              "total": 263.75})
        t = st.tax_of(1000, 9)  # 1000 / 4.09
        self.assertEqual((t["abgeltungsteuer"], t["soli"], t["kirchensteuer"]), (244.5, 13.45, 22.0))
        self.assertEqual(st.tax_of(-5, 0)["total"], 0.0)

    def test_allowance_comes_off_first(self):
        r = st.year_result([sale("aktien", 1500)], DC)
        self.assertEqual((r["allowance_used"], r["taxable"], r["tax"]["total"]), (1000.0, 500.0, 131.88))
        joint = st.de_config({"de": {"allowance_eur": 2000}})
        self.assertEqual(st.year_result([sale("aktien", 1500)], joint)["taxable"], 0.0)

    def test_share_losses_only_offset_share_gains(self):
        r = st.year_result([sale("aktien", -500), sale("sonstige", 300)], DC)
        self.assertEqual((r["income"], r["carry_aktien"]), (300.0, 500.0))
        r = st.year_result([sale("aktien", 500), sale("sonstige", -300)], DC)
        self.assertEqual((r["income"], r["carry_aktien"], r["carry_sonstige"]), (200.0, 0.0, 0.0))
        r = st.year_result([sale("aktien", 100), sale("sonstige", -300)], DC)
        self.assertEqual((r["income"], r["carry_sonstige"]), (0.0, 200.0))

    def test_carryforward_and_other_income(self):
        dc = st.de_config({"de": {"carryforward_eur": {"aktien": 400}, "other_income_eur": 250}})
        r = st.year_result([sale("aktien", 300)], dc)
        self.assertEqual((r["income"], r["carry_aktien"]), (250.0, 100.0))

    def test_asset_types(self):
        names = {"IWDA.L": "iShares Core MSCI World UCITS ETF", "MU": "Micron Technology, Inc."}
        self.assertEqual(st.asset_type("IWDA.L", DC, names), ("aktienfonds", True))
        self.assertEqual(st.asset_type("MU", DC, names), ("aktie", True))
        self.assertEqual(st.asset_type("BTC", DC, names), ("krypto", True))
        dc = st.de_config({"de": {"asset_types": {"IWDA.L": "mischfonds"}}})
        self.assertEqual(st.asset_type("IWDA.L", dc, names), ("mischfonds", False))
        with self.assertRaises(st.SteuerError):
            st.asset_type("X", st.de_config({"de": {"asset_types": {"X": "bond"}}}), {})


class Currency(unittest.TestCase):
    def test_parse_candles_from_execute_read(self):
        f = fx()
        self.assertEqual(f.rate("2026-11-13"), 1.25)
        self.assertEqual(f.rate("2026-11-15"), 1.25)  # weekend: the last close before
        with self.assertRaises(st.SteuerError):
            f.rate("2024-01-01")
        bad = {"interval": "OneDay", "candles": [{"instrumentId": 1001, "candles": []}]}
        with self.assertRaises(st.SteuerError):
            st.parse_candles(bad)

    def test_a_dollar_gain_can_be_a_euro_loss(self):
        # 5 shares bought for $1,500 at 1.00 (1,500 EUR), sold for $1,700 at 1.25 (1,360 EUR)
        lots = [{"id": "A-1", "date": st.day("2025-09-15"), "shares": 5.0, "cost": 1500.0}]
        s = st.simulate("AAPL", lots, 5, 340.0, st.day(TODAY), fx(), "aktie", DC)
        self.assertEqual((s["cost_eur"], s["proceeds_eur"], s["gain_eur"], s["pot"]), (1500.0, 1360.0, -140.0, "aktien"))

    def test_teilfreistellung_and_fifo(self):
        lots = [{"id": "F-1", "date": st.day("2026-03-02"), "shares": 10.0, "cost": 1000.0},
                {"id": "F-2", "date": st.day("2026-06-10"), "shares": 10.0, "cost": 2000.0}]
        s = st.simulate("IWDA.L", lots, 10, 125.0, st.day(TODAY), fx(), "aktienfonds", DC)
        # FIFO: the oldest lot, 800 EUR cost, 1,000 EUR proceeds: 200 gain, 70 % taxable
        self.assertEqual([u["id"] for u in s["lots"]], ["F-1"])
        self.assertEqual((s["gain_eur"], s["taxable_eur"], s["pot"]), (200.0, 140.0, "sonstige"))

    def test_vorabpauschale_reduces_the_gain(self):
        lots = [{"id": "F-1", "date": st.day("2026-03-02"), "shares": 10.0, "cost": 1000.0}]
        dc = st.de_config({"de": {"vorabpauschale_eur": {"IWDA.L": 20}}})
        s = st.simulate("IWDA.L", lots, 5, 125.0, st.day(TODAY), fx(), "aktienfonds", dc)
        self.assertEqual((s["vorabpauschale_eur"], s["gain_eur"]), (10.0, 90.0))


class OnTheEtoroFiles(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.p = {k: os.path.join(self.d, v) for k, v in {
            "portfolio": "portfolio.json", "prices": "prices.json", "state": "state/tax.json",
            "etoro-state": "state/etoro.json", "fx": "fx.json", "config": "config.json",
            "orders": "orders.json"}.items()}
        quiet(etoro.main, ["sync", os.path.join(EX, "summary-page1.json"), os.path.join(EX, "summary-page2.json"),
                           "--portfolio", self.p["portfolio"], "--prices", self.p["prices"],
                           "--state", self.p["etoro-state"]])
        quiet(st.main, ["fx", FX, "--fx", self.p["fx"]])
        self.config({})

    def tearDown(self):
        shutil.rmtree(self.d)

    def config(self, de):
        with open(self.p["config"], "w") as fh:
            json.dump({"broker": "etoro", "paper": True, "tax_country": "DE", "de": de}, fh)

    def args(self, *a, keys=("portfolio", "prices", "state", "etoro-state", "fx", "config")):
        out = list(a)
        for k in keys:
            out += ["--" + k, self.p[k]]
        return out + ["--today", TODAY]

    def test_report_in_euro(self):
        code, out, err = quiet(st.main, self.args("report", "--lots"))
        self.assertEqual(code, 0, err)
        self.assertIn("AAPL", out)
        self.assertIn("SIE.DE", out)
        self.assertIn("Nicht steuerliche Beratung", out)

    def test_year_from_etoro_history(self):
        quiet(etoro.main, ["history", os.path.join(EX, "history.json"), "--tax-state", self.p["state"]])
        code, out, err = quiet(st.main, self.args("year", "--json"))
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        by = {r["symbol"]: r for r in doc["sales"]}
        # AAPL: $200 basis at 1.00 = 200 EUR, $250 proceeds at 1.25 = 200 EUR: no gain in EUR
        self.assertEqual(by["AAPL"]["gain_eur"], 0.0)
        # NVDA: $180.50 basis at 1.20 = 150.42, $160 at 1.25 = 128: a share loss
        self.assertEqual((by["NVDA"]["gain_eur"], by["NVDA"]["pot"]), (-22.42, "aktien"))
        self.assertEqual(doc["result"]["carry_aktien"], 22.42)
        # the TSLA CFD (+$10 net of a $1 fee, closed 2026-05-02 at 1.25) is general-pot income
        self.assertEqual((by["TSLA"]["type"], by["TSLA"]["pot"], by["TSLA"]["taxable_eur"]), ("cfd", "sonstige", 7.2))
        self.assertEqual(doc["result"]["sonstige"], 7.2)

    def test_a_non_fifo_close_is_flagged(self):
        # a closed AAPL position opened 2026-04-01 while units bought 2025-09-15 are still held
        os.makedirs(os.path.dirname(self.p["state"]), exist_ok=True)
        with open(self.p["state"], "w") as fh:
            json.dump({"realized": [{"date": "2026-11-12", "symbol": "AAPL", "shares": 1, "proceeds": 340,
                                     "basis": 300, "lots": [{"id": "AAPL-1", "date": "2026-04-01", "shares": 1}]}]}, fh)
        code, out, _ = quiet(st.main, self.args("year"))
        self.assertIn("German FIFO counts the oldest units as sold", out)

    def test_sell_shows_the_effect_on_the_year(self):
        code, out, err = quiet(st.main, self.args("sell", "AAPL", "6"))
        self.assertEqual(code, 0, err)
        self.assertIn("AAPL-900001", out)
        self.assertIn("allowance left", out)

    def test_allowance_harvest_stays_inside_the_pauschbetrag(self):
        # AAPL: 5 units at 1,500 EUR (rate 1.00) are now 1,360 EUR; 2.5 units at 600 EUR are 680 EUR.
        # SIE.DE: 2 units, $200 at 1.25 = 160 EUR, now 184 EUR: +24 taxable.
        code, out, err = quiet(st.main, self.args("harvest", "--mode", "allowance", "--write",
                                                  keys=("portfolio", "prices", "state", "etoro-state", "fx",
                                                        "config", "orders")))
        self.assertEqual(code, 0, err)
        with open(self.p["orders"]) as fh:
            orders = json.load(fh)["orders"]
        self.assertTrue(orders)
        self.assertEqual(orders[0]["side"], "sell")
        self.assertTrue(any(o["side"] == "buy" for o in orders))
        props = json.loads(quiet(st.main, self.args("harvest", "--mode", "allowance", "--json"))[1])
        total = sum(p["sim"]["taxable_eur"] for p in props)
        self.assertLessEqual(total, 1000.0 + 0.01)
        self.assertGreater(total, 0)

    def test_loss_harvest_needs_something_to_offset(self):
        code, out, _ = quiet(st.main, self.args("harvest", "--mode", "losses"))
        self.assertIn("Nothing worth doing", out)
        # 3,000 EUR of share gains already realized: the NVDA share loss now saves tax
        os.makedirs(os.path.dirname(self.p["state"]), exist_ok=True)
        with open(self.p["state"], "w") as fh:
            json.dump({"realized": [{"date": "2026-11-02", "symbol": "MSFT", "shares": 10, "proceeds": 7500,
                                     "basis": 1000, "lots": [{"id": "MSFT-1", "date": "2025-09-15", "shares": 10}]}]}, fh)
        props = json.loads(quiet(st.main, self.args("harvest", "--mode", "losses", "--json"))[1])
        # NVDA is a dollar loss; AAPL's oldest lot is a dollar gain but a euro loss (the dollar fell)
        self.assertEqual([p["sim"]["symbol"] for p in props], ["NVDA", "AAPL"])
        self.assertEqual([u["id"] for u in props[1]["sim"]["lots"]], ["AAPL-900001"])
        self.assertTrue(all(p["tax_saved"] > 0 for p in props))

    def test_fund_only_gains_are_not_offset_by_share_losses(self):
        self.config({"asset_types": {"MSFT": "aktienfonds"}})
        os.makedirs(os.path.dirname(self.p["state"]), exist_ok=True)
        with open(self.p["state"], "w") as fh:
            json.dump({"realized": [{"date": "2026-11-02", "symbol": "MSFT", "shares": 10, "proceeds": 7500,
                                     "basis": 1000, "lots": [{"id": "MSFT-1", "date": "2025-09-15", "shares": 10}]}]}, fh)
        props = json.loads(quiet(st.main, self.args("harvest", "--mode", "losses", "--json"))[1])
        self.assertEqual(props, [])


if __name__ == "__main__":
    unittest.main()
