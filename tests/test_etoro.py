import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr

from _load import load, ROOT, FIX

etoro = load("trader-etoro", "etoro")
ticket = load("trader-broker", "ticket")
check = load("trader-risk", "check")
lots = load("trader-tax", "lots")
rebalance = load("trader-rebalance", "rebalance")

EX = os.path.join(FIX, "trader-etoro")
CFG_PATH = os.path.join(ROOT, "trader-etoro", "config.example.json")
TODAY = "2026-11-13"


def fx(name):
    return os.path.join(EX, name)


def quiet(fn, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = fn(argv)
    return code, out.getvalue(), err.getvalue()


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.pf = os.path.join(self.d, "portfolio.json")
        self.prices = os.path.join(self.d, "prices.json")
        self.est = os.path.join(self.d, "state", "etoro.json")
        self.tax = os.path.join(self.d, "state", "tax.json")

    def tearDown(self):
        shutil.rmtree(self.d)

    def sync(self, *files, extra=()):
        return quiet(etoro.main, ["sync"] + [fx(f) for f in files] + list(extra) +
                     ["--portfolio", self.pf, "--prices", self.prices, "--state", self.est])

    def read(self, path):
        with open(path) as fh:
            return json.load(fh)


class Sync(Base):
    def test_every_position_becomes_a_lot(self):
        code, out, err = self.sync("summary-page1.json", "summary-page2.json")
        self.assertEqual(code, 0, err)
        pf = self.read(self.pf)
        self.assertEqual(pf["cash"], 1500.0)
        self.assertEqual([p["ticker"] for p in pf["positions"]], ["AAPL", "NVDA", "SIE.DE"])
        aapl = pf["positions"][0]
        self.assertEqual(aapl["shares"], 7.5)
        self.assertEqual(aapl["etoro_instrument_id"], 1001)
        # oldest first, one lot per eToro position, cost = invested
        self.assertEqual([(l["id"], l["date"], l["cost"]) for l in aapl["lots"]],
                         [("AAPL-900001", "2025-09-15", 1500.0), ("AAPL-900002", "2026-03-02", 750.0)])
        self.assertEqual(self.read(self.prices)["prices"], {"AAPL": 340.0, "NVDA": 160.0, "SIE.DE": 115.0})
        st = self.read(self.est)
        self.assertEqual(st["instruments"]["NVDA"]["instrumentId"], 1137)
        self.assertEqual(st["account"], "demo")
        self.assertIn("leverage 2", out)

    def test_leveraged_and_short_positions_are_left_out(self):
        self.sync("summary-page1.json", "summary-page2.json")
        st = self.read(self.est)
        self.assertEqual([s["symbol"] for s in st["skipped"]], ["TSLA"])
        self.assertNotIn("TSLA", self.read(self.prices)["prices"])

    def test_a_missing_page_is_refused(self):
        code, _, err = self.sync("summary-page1.json")
        self.assertEqual(code, 1)
        self.assertIn("only 2 of 4 holdings", err)
        self.assertFalse(os.path.exists(self.pf))

    def test_positions_tool_needs_cash_and_drops_mirrors_and_shorts(self):
        code, _, err = self.sync("positions.json")
        self.assertEqual(code, 1)
        self.assertIn("--cash", err)
        code, out, err = self.sync("positions.json", extra=["--cash", "200"])
        self.assertEqual(code, 0, err)
        pf = self.read(self.pf)
        self.assertEqual(pf["cash"], 200.0)
        self.assertEqual(pf["positions"][0]["shares"], 5.0)
        self.assertIn("copy-trading", out)
        self.assertIn("short", out)

    def test_a_failed_call_is_not_read_as_empty(self):
        bad = os.path.join(self.d, "bad.json")
        with open(bad, "w") as fh:
            json.dump({"statusCode": 0, "holdings": []}, fh)
        code, _, err = quiet(etoro.main, ["sync", bad, "--portfolio", self.pf, "--prices", self.prices,
                                          "--state", self.est])
        self.assertEqual(code, 1)
        self.assertIn("statusCode 0", err)

    def test_the_pack_reads_the_synced_files(self):
        self.sync("summary-page1.json", "summary-page2.json")
        pf, pr = self.read(self.pf), self.read(self.prices)["prices"]
        held = lots.lots_of(pf)
        self.assertEqual(len(held["AAPL"]), 2)
        cands = lots.harvest(pf, pr, lots.day(TODAY), min_loss=100)
        self.assertEqual([c["ticker"] for c in cands], ["NVDA"])
        res = rebalance.plan(pf, pr, {"AAPL": 50.0, "NVDA": 40.0, "SIE.DE": 10.0},
                             {"cash_buffer_pct": 10, "max_position_pct": 60, "min_order_usd": 5,
                              "max_order_usd": 5000})
        self.assertTrue(res["orders"])


    def test_a_foreign_listing_is_priced_in_the_account_currency(self):
        # eToro quotes SIE.DE at 100 (EUR); the position is worth 230 USD for 2 units
        code, out, _ = self.sync("summary-page1.json", "summary-page2.json")
        self.assertEqual(self.read(self.prices)["prices"]["SIE.DE"], 115.0)
        self.assertIn("SIE.DE is quoted at 100.0 in its own currency", out)
        self.assertEqual(self.read(self.est)["native_quotes"], {"SIE.DE": 100.0})


class History(Base):
    def test_closed_trades_become_realized_sales(self):
        code, out, err = quiet(etoro.main, ["history", fx("history.json"), "--tax-state", self.tax])
        self.assertEqual(code, 0, err)
        rows = self.read(self.tax)["realized"]
        self.assertEqual([r["symbol"] for r in rows], ["AAPL", "NVDA"])
        aapl, nvda = rows
        self.assertEqual((aapl["gain"], aapl["long"], aapl["short"]), (50.0, 50.0, 0.0))
        self.assertEqual((nvda["proceeds"], nvda["basis"], nvda["gain"], nvda["short"]),
                         (160.0, 180.5, -20.5, -20.5))
        self.assertIn("leverage 5", out)
        cfd = self.read(self.tax)["cfd_realized"]
        self.assertEqual([(c["symbol"], c["gain"], c["leverage"]) for c in cfd], [("TSLA", 9.0, 5.0)])
        # running it again adds nothing
        quiet(etoro.main, ["history", fx("history.json"), "--tax-state", self.tax])
        self.assertEqual(len(self.read(self.tax)["realized"]), 2)

    def test_an_etoro_loss_sale_blocks_a_rebuy_as_a_wash_sale(self):
        quiet(etoro.main, ["history", fx("history.json"), "--tax-state", self.tax])
        realized = self.read(self.tax)["realized"]
        hits = lots.recent_loss_sales("NVDA", lots.day(TODAY), realized)
        self.assertEqual(len(hits), 1)


class Instruments(Base):
    def test_prices_and_eligibility(self):
        code, out, err = quiet(etoro.main, ["instruments", fx("instruments.json"), "--prices", self.prices,
                                            "--state", self.est])
        self.assertEqual(code, 0, err)
        self.assertEqual(self.read(self.prices)["prices"]["KO"], 70.0)
        st = self.read(self.est)["instruments"]
        self.assertEqual(st["KO"]["instrumentId"], 1002)
        self.assertIs(st["XYZ"]["allowOpenPosition"], False)
        self.assertIn("ZZZZ", out)
        # VOD.L's ask is in its own currency, so no price is guessed for it
        self.assertNotIn("VOD.L", self.read(self.prices)["prices"])
        self.assertIn("No price written for VOD.L", out)
        self.assertFalse(etoro.has_exchange_suffix("BRK.B"))
        self.assertFalse(etoro.has_exchange_suffix("AAPL"))
        self.assertTrue(etoro.has_exchange_suffix("VOD.L"))
        self.assertTrue(etoro.has_exchange_suffix("NEL.OL"))

    def test_sync_after_instruments_keeps_eligibility(self):
        quiet(etoro.main, ["instruments", fx("instruments.json"), "--prices", self.prices, "--state", self.est])
        self.sync("summary-page1.json", "summary-page2.json")
        st = self.read(self.est)["instruments"]
        self.assertEqual(st["AAPL"]["minPositionExposure"], 10)
        self.assertIn("KO", st)
        self.assertEqual(self.read(self.prices)["prices"]["AAPL"], 340.0)


class Close(Base):
    def test_fifo_closes_the_oldest_position_first(self):
        self.sync("summary-page1.json", "summary-page2.json")
        plan = etoro.close_plan(self.read(self.pf), "AAPL", 6)
        self.assertEqual([(c["positionId"], c["units"], c["full"]) for c in plan],
                         [(900001, 5.0, True), (900002, 1.0, False)])

    def test_specific_and_too_many(self):
        self.sync("summary-page1.json", "summary-page2.json")
        pf = self.read(self.pf)
        plan = etoro.close_plan(pf, "AAPL", 1, "specific", ["900002"])
        self.assertEqual(plan[0]["positionId"], 900002)
        with self.assertRaises(etoro.EtoroError):
            etoro.close_plan(pf, "AAPL", 8)


class BrokerOnEtoro(Base):
    def setUp(self):
        super().setUp()
        self.sync("summary-page1.json", "summary-page2.json")
        quiet(etoro.main, ["instruments", fx("instruments.json"), "--prices", self.prices, "--state", self.est])
        self.cfg = os.path.join(self.d, "config.json")
        cfg = self.read(CFG_PATH)
        cfg["min_order_usd"] = 1  # so eToro's own $10 minimum is the gate that fires
        with open(self.cfg, "w") as fh:
            json.dump(cfg, fh)
        self.orders = os.path.join(self.d, "orders.json")
        self.risk = os.path.join(self.d, "state", "risk.json")
        self.state = os.path.join(self.d, "state", "broker.json")
        orders = [{"symbol": "KO", "side": "buy", "notional": "300", "type": "market", "time_in_force": "day"},
                  {"symbol": "AAPL", "side": "sell", "qty": "6", "type": "market", "time_in_force": "day"},
                  {"symbol": "NVDA", "side": "buy", "notional": "8", "type": "market", "time_in_force": "day"},
                  {"symbol": "XYZ", "side": "buy", "notional": "100", "type": "market", "time_in_force": "day"}]
        with open(self.orders, "w") as fh:
            json.dump({"orders": orders}, fh)

    def args(self, *extra):
        return list(extra) + ["--orders", self.orders, "--config", self.cfg, "--risk", self.risk,
                              "--state", self.state, "--today", TODAY, "--portfolio", self.pf,
                              "--etoro-state", self.est]

    def run_risk(self):
        return quiet(check.main, ["--orders", self.orders, "--config", self.cfg, "--portfolio", self.pf,
                                  "--prices", self.prices, "--state", self.state, "--today", TODAY,
                                  "--out", self.risk])

    def test_example_config_is_etoro_and_virtual(self):
        cfg = self.read(CFG_PATH)
        self.assertEqual(cfg["broker"], "etoro")
        self.assertIs(cfg["paper"], True)

    def test_buy_ticket_is_for_the_etoro_app(self):
        self.run_risk()
        code, text, _ = quiet(ticket.main, self.args("show", "--index", "1"))
        self.assertEqual(code, 0, text)
        self.assertIn("eToro VIRTUAL (demo) account", text)
        self.assertIn("instrument id 1002", text)
        self.assertIn("leverage x1", text)
        self.assertNotIn("place_stock_order", text)
        self.assertIn("read only", text)

    def test_sell_ticket_names_the_positions_to_close(self):
        self.run_risk()
        code, text, _ = quiet(ticket.main, self.args("show", "--index", "2"))
        self.assertIn("close position 900001", text)
        self.assertIn("partially close position 900002", text)

    def test_a_harvest_sell_closes_the_lots_it_named(self):
        order = {"symbol": "AAPL", "side": "sell", "qty": "2.5", "type": "market", "time_in_force": "day",
                 "lots": ["AAPL-900002"]}
        plan, why = ticket._etoro_close_plan(order, self.read(self.pf))
        self.assertIsNone(why)
        self.assertEqual([(c["positionId"], c["full"]) for c in plan], [(900002, True)])
        order["lots"] = ["AAPL-999"]
        self.assertIsNone(ticket._etoro_close_plan(order, self.read(self.pf))[0])

    def test_below_minimum_and_not_tradable_are_not_ready(self):
        self.run_risk()
        _, text, _ = quiet(ticket.main, self.args("show", "--index", "3"))
        self.assertIn("NOT READY for eToro", text)
        _, text, _ = quiet(ticket.main, self.args("show", "--index", "4"))
        self.assertIn("NOT READY", text)

    def test_the_yes_flow_ends_with_the_user_placing_it(self):
        self.run_risk()
        code, text, _ = quiet(ticket.main, self.args("approve", "--index", "1", "--reply", "sure"))
        self.assertIn("Not recorded", text)
        code, text, _ = quiet(ticket.main, self.args("approve", "--index", "1", "--reply", "yes"))
        self.assertEqual(code, 0, text)
        self.assertIn("place it yourself in eToro", text)
        code, text, _ = quiet(ticket.main, self.args("result", "--index", "1", "--status", "placed",
                                                     "--broker-id", "900010"))
        self.assertEqual(code, 0, text)
        self.assertEqual([r["status"] for r in self.read(self.state)["orders"]], ["approved", "placed"])


if __name__ == "__main__":
    unittest.main()
