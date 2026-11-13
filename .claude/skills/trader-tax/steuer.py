#!/usr/bin/env python3
"""German tax arithmetic for the trader pack (Abgeltungsteuer). Standard library only.

Not tax advice. It does the arithmetic German rules ask for, on the lots in
trader/portfolio.json and the sales in trader/state/tax.json, and nothing
else. A Steuerberater decides what applies to you.

  fx        eToro EUR/USD daily candles -> trader/fx.json (every gain is in EUR)
  report    open lots: cost and value in EUR, gain, the taxable part
  sell      what selling N units would realize: FIFO, EUR, which loss pot
  year      the year so far: pots, Sparer-Pauschbetrag used, estimated tax
  harvest   use the rest of the allowance (sell winners, buy back), or
            realize losses that offset this year's taxable gains

    python3 steuer.py fx trader/etoro/eurusd.json
    python3 steuer.py report
    python3 steuer.py sell MU 0.5
    python3 steuer.py year
    python3 steuer.py harvest --mode allowance --write

The rules it applies (private investor, shares and funds bought after 2008):

  * Abgeltungsteuer 25 % plus 5.5 % Solidaritaetszuschlag, plus Kirchensteuer
    8 or 9 % if set (then the base rate falls: tax = income / (4 + k)).
  * Sparer-Pauschbetrag 1,000 EUR a year (2,000 EUR for a joint return).
  * No holding period: short and long term are taxed the same.
  * FIFO is the law for securities in collective custody (par. 20 (4) EStG):
    the oldest units count as sold, whichever eToro position you close.
  * Every amount in EUR: cost at the EUR/USD rate of the buy day, proceeds
    at the rate of the sell day, so currency moves are part of the gain.
  * Two loss pots: losses from SHARES (Aktien) only offset gains from shares;
    other losses (funds, ETFs) offset any capital income. Unused losses carry
    forward.
  * Teilfreistellung for funds: 30 % of an equity fund's gain or loss is tax
    free (mixed fund 15 %, real estate fund 60 %, foreign real estate 80 %).
  * No wash-sale rule.
"""

import argparse
import datetime
import json
import os
import re
import sys

EPS = 1e-9
TEILFREISTELLUNG = {"aktie": 0.0, "aktienfonds": 0.30, "mischfonds": 0.15, "immobilienfonds": 0.60,
                    "auslands_immobilienfonds": 0.80, "sonstiger_fonds": 0.0, "andere": 0.0, "krypto": 0.0}
TYPES = tuple(TEILFREISTELLUNG)
FUND_WORDS = re.compile(r"\b(ETF|ETC|UCITS|FUND|FONDS|ISHARES|VANGUARD|XTRACKERS|AMUNDI|SPDR|INVESCO|"
                        r"LYXOR|WISDOMTREE|VANECK|HSBC MSCI|L&G)\b", re.I)
CRYPTO = {"BTC", "ETH", "XRP", "SOL", "ADA", "DOGE", "LTC", "BCH", "DOT", "LINK", "AVAX", "MATIC",
          "TRX", "XLM", "SHIB", "UNI", "ETC", "ALGO", "ATOM", "NEAR"}
NOT_ADVICE = ("Nicht steuerliche Beratung / not tax advice: arithmetic on your lots under German rules. "
              "With eToro, a foreign broker, nothing is withheld: you declare it in Anlage KAP (and "
              "KAP-INV for funds) yourself. Check with a Steuerberater before you act.")
DEFAULTS = {"allowance_eur": 1000.0, "church_tax_pct": 0.0, "asset_types": {},
            "carryforward_eur": {"aktien": 0.0, "sonstige": 0.0}, "other_income_eur": 0.0,
            "vorabpauschale_eur": {}}


class SteuerError(Exception):
    pass


# ---------------------------------------------------------------- files

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise SteuerError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise SteuerError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def day(s):
    try:
        return datetime.date.fromisoformat(str(s)[:10])
    except ValueError:
        raise SteuerError("not a date (YYYY-MM-DD): %r" % s)


def eur(x):
    s = "{:,.2f}".format(abs(x))
    return ("-" if x < -0.004 else "") + s + " EUR"


def usd(x):
    return "$" + "{:,.2f}".format(x)


def fmt_qty(x):
    s = ("%.6f" % x).rstrip("0").rstrip(".")
    return s or "0"


def de_config(cfg):
    c = dict(DEFAULTS)
    c.update((cfg or {}).get("de") or {})
    cf = dict(DEFAULTS["carryforward_eur"])
    cf.update(c.get("carryforward_eur") or {})
    c["carryforward_eur"] = cf
    return c


# ---------------------------------------------------------------- EUR/USD

def parse_candles(doc):
    """eToro candles (raw, or execute-read's wrapper with the JSON in "body") -> {date: close}."""
    if isinstance(doc, dict) and isinstance(doc.get("body"), str):
        if doc.get("statusCode") not in (None, 200):
            raise SteuerError("the candle read failed with statusCode %s" % doc.get("statusCode"))
        doc = json.loads(doc["body"])
    out = {}
    groups = (doc or {}).get("candles") or []
    for g in groups:
        if g.get("instrumentId") not in (None, 1):
            raise SteuerError("these candles are for instrument %s, not EUR/USD (instrument 1)" % g.get("instrumentId"))
        for c in g.get("candles") or []:
            if c.get("close"):
                out[str(c["fromDate"])[:10]] = float(c["close"])
    if not out:
        raise SteuerError("no candles in this file")
    if (doc or {}).get("interval") not in (None, "OneDay"):
        raise SteuerError("use daily candles (OneDay), not %s" % doc.get("interval"))
    return out


class Fx:
    """USD per EUR by date; EUR amount = USD amount / rate. Account in EUR -> no conversion."""

    def __init__(self, doc, account_currency="USD"):
        self.ccy = (account_currency or "USD").upper()
        self.rates = {day(k): float(v) for k, v in ((doc or {}).get("rates") or {}).items()}
        self.dates = sorted(self.rates)

    def rate(self, d):
        if self.ccy == "EUR":
            return 1.0
        if self.ccy != "USD":
            raise SteuerError("account currency %s: only USD and EUR accounts are supported" % self.ccy)
        d = day(d) if not isinstance(d, datetime.date) else d
        if not self.dates:
            raise SteuerError("no EUR/USD rates: read eToro's EUR/USD candles and run steuer.py fx")
        best = None
        for x in self.dates:
            if x <= d:
                best = x
            else:
                break
        if best is None or (d - best).days > 7:
            raise SteuerError("no EUR/USD rate near %s (have %s to %s): read more daily candles"
                              % (d, self.dates[0], self.dates[-1]))
        return self.rates[best]

    def to_eur(self, amount, d):
        return amount / self.rate(d)

    def latest(self):
        return self.dates[-1] if self.dates else None


# ---------------------------------------------------------------- asset types

def asset_type(sym, dc, names):
    """(type, inferred) for a symbol: the config wins, else a guess from eToro's name."""
    t = (dc.get("asset_types") or {}).get(sym)
    if t:
        if t not in TYPES:
            raise SteuerError("asset_types %s: %r is not one of %s" % (sym, t, ", ".join(TYPES)))
        return t, False
    if sym.upper() in CRYPTO:
        return "krypto", True
    name = names.get(sym) or ""
    if FUND_WORDS.search(name):
        return "aktienfonds", True
    return "aktie", True


def names_from(etoro_state):
    return {s: (v or {}).get("name") or "" for s, v in ((etoro_state or {}).get("instruments") or {}).items()}


def pot_of(t):
    if t == "aktie":
        return "aktien"
    if t == "krypto":
        return "krypto"
    return "sonstige"


# ---------------------------------------------------------------- lots

def lots_of(portfolio):
    out = {}
    for p in (portfolio or {}).get("positions", []):
        t = str(p.get("ticker") or p.get("symbol") or "").upper()
        lots = []
        for i, l in enumerate(p.get("lots", []), 1):
            sh, cost = float(l.get("shares", 0)), float(l.get("cost", 0))
            if sh > EPS:
                lots.append({"id": l.get("id") or "%s-%d" % (t, i), "date": day(l.get("date")),
                             "shares": sh, "cost": cost})
        if not lots and float(p.get("shares", 0) or 0) > 0:
            raise SteuerError("%s has shares but no lots; run trader-etoro sync" % t)
        lots.sort(key=lambda l: (l["date"], l["id"]))
        if t:
            out[t] = lots
    return out


def held_units(lots):
    return sum(l["shares"] for l in lots)


def simulate(sym, lots, units, price_usd, sold, fx, ttype, dc):
    """Sell `units` FIFO at price_usd on `sold`. EUR result per German rules."""
    if units > held_units(lots) + EPS:
        raise SteuerError("selling %s %s but only %s are held" % (fmt_qty(units), sym, fmt_qty(held_units(lots))))
    used, left = [], units
    proceeds_eur = cost_eur = 0.0
    r_sale = fx.rate(sold)
    for l in lots:
        if left <= EPS:
            break
        take = min(left, l["shares"])
        c_usd = l["cost"] * take / l["shares"]
        c_eur = fx.to_eur(c_usd, l["date"])
        p_eur = price_usd * take / r_sale
        used.append({"id": l["id"], "acquired": l["date"].isoformat(), "shares": round(take, 6),
                     "cost_eur": round(c_eur, 2), "proceeds_eur": round(p_eur, 2),
                     "gain_eur": round(p_eur - c_eur, 2)})
        proceeds_eur += p_eur
        cost_eur += c_eur
        left -= take
    vp_total = float((dc.get("vorabpauschale_eur") or {}).get(sym, 0) or 0)
    vp = vp_total * units / held_units(lots) if vp_total else 0.0
    gain = proceeds_eur - cost_eur - vp
    tf = TEILFREISTELLUNG[ttype]
    return {"symbol": sym, "type": ttype, "units": round(units, 6), "price_usd": price_usd,
            "proceeds_eur": round(proceeds_eur, 2), "cost_eur": round(cost_eur, 2),
            "vorabpauschale_eur": round(vp, 2), "gain_eur": round(gain, 2),
            "teilfreistellung": tf, "taxable_eur": round(gain * (1 - tf), 2), "pot": pot_of(ttype),
            "lots": used, "eur_usd": r_sale}


# ---------------------------------------------------------------- the year

def realized_rows(state, year, fx, dc, names, portfolio=None):
    """Sales in `year` from tax.json, in EUR, with their pot. Returns (rows, notes)."""
    rows, notes = [], []
    open_lots = lots_of(portfolio) if portfolio else {}
    for r in (state or {}).get("realized", []):
        if not str(r.get("date", "")).startswith(str(year)):
            continue
        sym = str(r.get("symbol", "")).upper()
        sold = day(r["date"])
        t, _ = asset_type(sym, dc, names)
        proceeds = fx.to_eur(float(r.get("proceeds", 0)), sold)
        lots = r.get("lots") or []
        basis_usd = float(r.get("basis", 0))
        cost = 0.0
        if lots and all(l.get("basis") is not None for l in lots):
            for l in lots:
                cost += fx.to_eur(float(l["basis"]), l.get("acquired") or l.get("date") or sold)
        else:
            sh_tot = sum(float(l.get("shares", 0)) for l in lots) or 1.0
            for l in lots or [{"shares": 1.0}]:
                d = l.get("acquired") or l.get("date") or sold
                cost += fx.to_eur(basis_usd * float(l.get("shares", 0)) / sh_tot, d)
            if not lots:
                notes.append("%s sale on %s has no purchase date: converted its cost at the sale date" % (sym, sold))
        opened = min((day(l.get("acquired") or l.get("date")) for l in lots
                      if l.get("acquired") or l.get("date")), default=None)
        if opened:
            older = [l for l in open_lots.get(sym, []) if l["date"] < opened]
            if older:
                notes.append("%s: the position closed on %s was opened %s, but you still hold units bought "
                             "%s. German FIFO counts the oldest units as sold, so the real taxable result "
                             "can differ from this figure" % (sym, sold, opened, older[0]["date"]))
        gain = proceeds - cost
        row = {"date": sold.isoformat(), "symbol": sym, "type": t, "pot": pot_of(t),
               "proceeds_eur": round(proceeds, 2), "cost_eur": round(cost, 2), "gain_eur": round(gain, 2),
               "taxable_eur": round(gain * (1 - TEILFREISTELLUNG[t]), 2)}
        if t == "krypto" and opened:
            try:
                anniv = opened.replace(year=opened.year + 1)
            except ValueError:
                anniv = opened.replace(year=opened.year + 1, day=28)
            row["held_over_a_year"] = sold > anniv
        rows.append(row)
    for r in (state or {}).get("cfd_realized", []):
        if not str(r.get("date", "")).startswith(str(year)):
            continue
        # a CFD's result is capital income in the general pot (no Teilfreistellung), in EUR at
        # the close date
        gain = fx.to_eur(float(r.get("gain", 0)), r["date"])
        rows.append({"date": str(r["date"])[:10], "symbol": str(r.get("symbol", "")).upper(), "type": "cfd",
                     "pot": "sonstige", "proceeds_eur": None, "cost_eur": None,
                     "gain_eur": round(gain, 2), "taxable_eur": round(gain, 2)})
    rows.sort(key=lambda x: x["date"])
    return rows, notes


def tax_of(income, church_pct):
    """Abgeltungsteuer + Soli + Kirchensteuer on `income` (EUR)."""
    if income <= 0:
        return {"abgeltungsteuer": 0.0, "soli": 0.0, "kirchensteuer": 0.0, "total": 0.0}
    k = float(church_pct or 0) / 100.0
    est = income / (4 + k)
    soli, kist = est * 0.055, est * k
    return {"abgeltungsteuer": round(est, 2), "soli": round(soli, 2), "kirchensteuer": round(kist, 2),
            "total": round(est + soli + kist, 2)}


def year_result(rows, dc, extra=()):
    """Net the pots the German way. extra: more rows (a planned sale) to add."""
    aktien_gain = aktien_loss = sonst = 0.0
    krypto_short = 0.0
    for r in list(rows) + list(extra):
        if r["pot"] == "aktien":
            if r["taxable_eur"] >= 0:
                aktien_gain += r["taxable_eur"]
            else:
                aktien_loss += -r["taxable_eur"]
        elif r["pot"] == "krypto":
            if not r.get("held_over_a_year"):
                krypto_short += r["gain_eur"]
        else:
            sonst += r["taxable_eur"]
    sonst += float(dc.get("other_income_eur") or 0)
    cf = dc["carryforward_eur"]
    a_net = aktien_gain - aktien_loss - float(cf.get("aktien") or 0)
    a_carry = max(0.0, -a_net)
    a_net = max(0.0, a_net)
    s_net = sonst - float(cf.get("sonstige") or 0)
    total = a_net + s_net
    s_carry = max(0.0, -total)
    total = max(0.0, total)
    allowance = float(dc.get("allowance_eur") or 0)
    used = min(allowance, total)
    taxable = total - used
    return {"aktien_gains": round(aktien_gain, 2), "aktien_losses": round(aktien_loss, 2),
            "sonstige": round(sonst, 2), "income": round(total, 2), "allowance": allowance,
            "allowance_used": round(used, 2), "allowance_left": round(allowance - used, 2),
            "taxable": round(taxable, 2), "tax": tax_of(taxable, dc.get("church_tax_pct")),
            "carry_aktien": round(a_carry, 2), "carry_sonstige": round(s_carry, 2),
            "krypto_private_gain": round(krypto_short, 2)}


# ---------------------------------------------------------------- harvest

def fifo_prefix_for_gain(sym, lots, price, today, fx, ttype, dc, target):
    """Fewest FIFO units whose taxable gain reaches `target` EUR (or all of them, if never)."""
    tf = TEILFREISTELLUNG[ttype]
    r = fx.rate(today)
    cum_units = cum_tax = 0.0
    for l in lots:
        per_unit = (price / r - fx.to_eur(l["cost"] / l["shares"], l["date"])) * (1 - tf)
        lot_tax = per_unit * l["shares"]
        if cum_tax + lot_tax >= target - 0.005 and per_unit > 0:
            need = (target - cum_tax) / per_unit
            return cum_units + max(0.0, min(l["shares"], need))
        cum_units += l["shares"]
        cum_tax += lot_tax
    return cum_units


def best_loss_prefix(lots, price, today, fx, ttype):
    """FIFO units (at lot boundaries) that realize the largest taxable loss. (units, loss)."""
    tf = TEILFREISTELLUNG[ttype]
    r = fx.rate(today)
    best, cum_u, cum = (0.0, 0.0), 0.0, 0.0
    for l in lots:
        cum += (price * l["shares"] / r - fx.to_eur(l["cost"], l["date"])) * (1 - tf)
        cum_u += l["shares"]
        if cum < best[1]:
            best = (cum_u, cum)
    return best


def harvest(portfolio, prices, today, fx, dc, names, rows, mode="both", min_eur=10.0):
    """Proposals: fill the allowance with gains, and/or realize losses that cut this year's tax."""
    out = []
    held = lots_of(portfolio)
    base = year_result(rows, dc)
    if mode in ("allowance", "both") and base["allowance_left"] > min_eur:
        left = base["allowance_left"]
        winners = []
        for sym, lots in sorted(held.items()):
            t, _ = asset_type(sym, dc, names)
            if t == "krypto" or not prices.get(sym):
                continue
            whole = simulate(sym, lots, held_units(lots), prices[sym], today, fx, t, dc)
            if whole["taxable_eur"] > 0:
                winners.append((whole["taxable_eur"], sym, t, lots))
        for _, sym, t, lots in sorted(winners, reverse=True):
            if left <= min_eur:
                break
            units = fifo_prefix_for_gain(sym, lots, prices[sym], today, fx, t, dc, left)
            if units <= EPS:
                continue
            sim = simulate(sym, lots, units, prices[sym], today, fx, t, dc)
            if sim["taxable_eur"] <= 0:
                continue
            after = year_result(rows, dc, [sim])
            if after["taxable"] > base["taxable"] + 0.005:
                units_ok = units
                # trim to stay inside the allowance
                while units_ok > EPS and after["taxable"] > base["taxable"] + 0.005:
                    units_ok *= 0.98
                    sim = simulate(sym, lots, units_ok, prices[sym], today, fx, t, dc)
                    after = year_result(rows, dc, [sim])
            rows = list(rows) + [sim]
            left = year_result(rows, dc)["allowance_left"]
            out.append({"kind": "allowance", "sim": sim, "tax_saved_later": None})
    if mode in ("losses", "both"):
        cur = year_result(rows, dc)
        if cur["taxable"] > 0:
            cands = []
            for sym, lots in sorted(held.items()):
                t, _ = asset_type(sym, dc, names)
                if t == "krypto" or not prices.get(sym):
                    continue
                units, loss = best_loss_prefix(lots, prices[sym], today, fx, t)
                if units > EPS and -loss >= min_eur:
                    cands.append((loss, sym, t, lots, units))
            for loss, sym, t, lots, units in sorted(cands):
                sim = simulate(sym, lots, units, prices[sym], today, fx, t, dc)
                before = year_result(rows, dc)
                after = year_result(rows, dc, [sim])
                saved = round(before["tax"]["total"] - after["tax"]["total"], 2)
                if saved <= 0.005:
                    continue
                rows = list(rows) + [sim]
                out.append({"kind": "loss", "sim": sim, "tax_saved": saved})
    return out


def harvest_orders(props):
    orders = []
    for p in props:
        s = p["sim"]
        lot_ids = [u["id"] for u in s["lots"]]
        if p["kind"] == "allowance":
            why = ("German tax: sell %s %s (oldest units first, FIFO) to realize %s taxable inside your "
                   "Sparer-Pauschbetrag, then buy back. No wash-sale rule in Germany; the buy-back raises "
                   "your cost basis so less is taxed later. Not tax advice."
                   % (fmt_qty(s["units"]), s["symbol"], eur(s["taxable_eur"])))
        else:
            why = ("German tax: sell %s %s (FIFO) to realize a %s taxable loss in the %s pot, saving about "
                   "%s this year. Not tax advice." % (fmt_qty(s["units"]), s["symbol"], eur(s["taxable_eur"]),
                                                     s["pot"], eur(p["tax_saved"])))
        orders.append({"symbol": s["symbol"], "side": "sell", "qty": fmt_qty(s["units"]), "type": "market",
                       "time_in_force": "day", "why": why, "lots": lot_ids})
        if p["kind"] == "allowance":
            usd_amt = int(round(s["units"] * s["price_usd"]))
            if usd_amt >= 1:
                orders.append({"symbol": s["symbol"], "side": "buy", "notional": str(usd_amt), "type": "market",
                               "time_in_force": "day",
                               "why": "buy back after the allowance sale of %s (place it after the sell)" % s["symbol"]})
    return orders


# ---------------------------------------------------------------- CLI

def _inputs(a, need_prices=True):
    cfg = read_json(a.config, "config", required=False) or {}
    dc = de_config(cfg)
    est = read_json(a.etoro_state, "eToro state", required=False) or {}
    fx = Fx(read_json(a.fx, "EUR/USD rates (run steuer.py fx)", required=False), est.get("currency") or "USD")
    pf = read_json(a.portfolio, "portfolio (run trader-etoro sync)", required=need_prices)
    pdoc = read_json(a.prices, "prices", required=False) or {}
    prices = {str(k).upper(): float(v) for k, v in (pdoc.get("prices", pdoc) or {}).items()
              if isinstance(v, (int, float))}
    state = read_json(a.state, "tax state", required=False) or {}
    today = day(a.today) if a.today else datetime.date.today()
    return cfg, dc, est, fx, pf, prices, state, today


def _type_notes(syms, dc, names):
    out = []
    for s in sorted(set(syms)):
        t, inferred = asset_type(s, dc, names)
        if inferred and t != "aktie":
            out.append("%s counted as %s (%d %% tax free) from its name; set de.asset_types in "
                       "trader/config.json if that is wrong" % (s, t, int(TEILFREISTELLUNG[t] * 100)))
    return out


def cmd_fx(a):
    rates = {}
    for p in a.files:
        rates.update(parse_candles(read_json(p, "EUR/USD candles")))
    old = read_json(a.fx, "EUR/USD rates", required=False) or {}
    merged = dict(old.get("rates") or {})
    merged.update(rates)
    merged = dict(sorted(merged.items()))
    write_json(a.fx, {"pair": "EURUSD", "meaning": "USD per 1 EUR, daily close",
                      "source": "eToro EUR/USD (instrument 1) daily candles", "rates": merged})
    ks = list(merged)
    print("EUR/USD: %d days, %s to %s. Wrote %s." % (len(ks), ks[0], ks[-1], a.fx))
    print("These are eToro's closes, not the ECB reference rate; close enough to estimate, but your "
          "return should use the rate your Steuerberater accepts.")
    return 0


def cmd_report(a):
    cfg, dc, est, fx, pf, prices, state, today = _inputs(a)
    names = names_from(est)
    held = lots_of(pf)
    rows = []
    for sym, lots in sorted(held.items()):
        t, _ = asset_type(sym, dc, names)
        if not prices.get(sym):
            print("%s: no price in trader/prices.json; skipped" % sym)
            continue
        s = simulate(sym, lots, held_units(lots), prices[sym], today, fx, t, dc)
        rows.append(s)
    print("%-9s %-12s %12s %12s %12s %12s" % ("ticker", "type", "cost", "value", "gain", "taxable"))
    for s in rows:
        print("%-9s %-12s %12s %12s %12s %12s" % (s["symbol"], s["type"], eur(s["cost_eur"]),
                                                   eur(s["proceeds_eur"]), eur(s["gain_eur"]), eur(s["taxable_eur"])))
        if a.lots:
            for u in s["lots"]:
                print("    %-22s bought %s  %s units  cost %s  gain %s" % (
                    u["id"], u["acquired"], fmt_qty(u["shares"]), eur(u["cost_eur"]), eur(u["gain_eur"])))
    if rows:
        print("Values at EUR/USD %.5f. Stock and fund results go to different loss pots." % rows[0]["eur_usd"])
    for n in _type_notes(held, dc, names):
        print("Note: " + n)
    print(NOT_ADVICE)
    return 0


def cmd_sell(a):
    cfg, dc, est, fx, pf, prices, state, today = _inputs(a)
    names = names_from(est)
    sym = a.symbol.upper()
    lots = lots_of(pf).get(sym)
    if not lots:
        raise SteuerError("you hold no %s" % sym)
    price = a.price if a.price is not None else prices.get(sym)
    if not price:
        raise SteuerError("no price for %s: pass --price" % sym)
    t, _ = asset_type(sym, dc, names)
    s = simulate(sym, lots, a.units, price, today, fx, t, dc)
    rows, notes = realized_rows(state, today.year, fx, dc, names, pf)
    before, after = year_result(rows, dc), year_result(rows, dc, [s])
    if a.json:
        print(json.dumps({"sale": s, "year_before": before, "year_after": after}, indent=2))
        return 0
    print("Selling %s %s at %s (EUR/USD %.5f), FIFO:" % (fmt_qty(a.units), sym, usd(price), s["eur_usd"]))
    for u in s["lots"]:
        print("  %-22s bought %s  %s units  cost %s  proceeds %s  gain %s" % (
            u["id"], u["acquired"], fmt_qty(u["shares"]), eur(u["cost_eur"]), eur(u["proceeds_eur"]), eur(u["gain_eur"])))
    print("Gain %s%s; %s (%s); taxable %s in the %s pot." % (
        eur(s["gain_eur"]), (" after %s Vorabpauschale" % eur(s["vorabpauschale_eur"])) if s["vorabpauschale_eur"] else "",
        s["type"], "%d %% Teilfreistellung" % int(s["teilfreistellung"] * 100), eur(s["taxable_eur"]), s["pot"]))
    if t == "krypto":
        print("Crypto is a private sale (par. 23 EStG): tax free after one year, otherwise your personal "
              "rate; not in the Abgeltungsteuer figures below.")
    print("This year: estimated tax %s before, %s after (allowance left %s -> %s)." % (
        eur(before["tax"]["total"]), eur(after["tax"]["total"]), eur(before["allowance_left"]), eur(after["allowance_left"])))
    if s["pot"] == "aktien" and s["taxable_eur"] < 0 and after["carry_aktien"] > before["carry_aktien"]:
        print("Part of this share loss only carries forward: share losses offset share gains only.")
    for n in notes + _type_notes([sym], dc, names):
        print("Note: " + n)
    print(NOT_ADVICE)
    return 0


def cmd_year(a):
    cfg, dc, est, fx, pf, prices, state, today = _inputs(a, need_prices=False)
    names = names_from(est)
    year = a.year or today.year
    rows, notes = realized_rows(state, year, fx, dc, names, pf)
    res = year_result(rows, dc)
    if a.json:
        print(json.dumps({"year": year, "sales": rows, "result": res, "notes": notes}, indent=2))
        return 0
    print("%d, sales recorded in trader/state/tax.json (run trader-etoro history first):" % year)
    for r in rows:
        print("  %s %-9s %-12s gain %12s  taxable %12s  pot %s" % (r["date"], r["symbol"], r["type"],
                                                               eur(r["gain_eur"]), eur(r["taxable_eur"]), r["pot"]))
    if not rows:
        print("  no sales")
    print("Share pot: gains %s, losses %s. Other pot (funds, other income): %s." % (
        eur(res["aktien_gains"]), eur(res["aktien_losses"]), eur(res["sonstige"])))
    print("Capital income %s; Sparer-Pauschbetrag used %s of %s, %s left." % (
        eur(res["income"]), eur(res["allowance_used"]), eur(res["allowance"]), eur(res["allowance_left"])))
    t = res["tax"]
    print("Taxable %s -> Abgeltungsteuer %s + Soli %s%s = about %s." % (
        eur(res["taxable"]), eur(t["abgeltungsteuer"]), eur(t["soli"]),
        (" + Kirchensteuer %s" % eur(t["kirchensteuer"])) if t["kirchensteuer"] else "", eur(t["total"])))
    if res["carry_aktien"] or res["carry_sonstige"]:
        print("Losses to carry forward: shares %s, other %s." % (eur(res["carry_aktien"]), eur(res["carry_sonstige"])))
    if res["krypto_private_gain"]:
        print("Crypto held under a year: %s private gain (par. 23 EStG, personal rate, 1,000 EUR Freigrenze)."
              % eur(res["krypto_private_gain"]))
    print("Dividends and interest are not in tax.json: add them as de.other_income_eur.")
    for n in notes:
        print("Note: " + n)
    print(NOT_ADVICE)
    return 0


def cmd_harvest(a):
    cfg, dc, est, fx, pf, prices, state, today = _inputs(a)
    names = names_from(est)
    rows, notes = realized_rows(state, today.year, fx, dc, names, pf)
    props = harvest(pf, prices, today, fx, dc, names, rows, a.mode, a.min_eur)
    if a.json:
        if a.write and props:
            write_json(a.orders, {"orders": harvest_orders(props), "source": "trader-tax steuer.py harvest"})
        print(json.dumps(props, indent=2))
        return 0
    if not props:
        res = year_result(rows, dc)
        print("Nothing worth doing: %s of allowance left, %s taxable so far this year."
              % (eur(res["allowance_left"]), eur(res["taxable"])))
    else:
        for p in props:
            s = p["sim"]
            if p["kind"] == "allowance":
                print("ALLOWANCE  sell %s %s (FIFO) -> taxable gain %s, tax free inside the Pauschbetrag; buy back."
                      % (fmt_qty(s["units"]), s["symbol"], eur(s["taxable_eur"])))
            else:
                print("LOSS       sell %s %s (FIFO) -> taxable loss %s (%s pot), saves about %s this year."
                      % (fmt_qty(s["units"]), s["symbol"], eur(s["taxable_eur"]), s["pot"], eur(p["tax_saved"])))
            print("           closes %s" % ", ".join(u["id"] for u in s["lots"]))
    for n in notes + _type_notes(lots_of(pf), dc, names):
        print("Note: " + n)
    if props and a.write:
        write_json(a.orders, {"orders": harvest_orders(props), "source": "trader-tax steuer.py harvest"})
        print("Wrote the proposals to %s. Next: /trader-risk, then /trader-broker, one yes per order." % a.orders)
    print(NOT_ADVICE)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="German tax arithmetic (trader-tax). Not tax advice.")
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--portfolio", default="trader/portfolio.json")
        p.add_argument("--prices", default="trader/prices.json")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--state", default="trader/state/tax.json")
        p.add_argument("--etoro-state", default="trader/state/etoro.json")
        p.add_argument("--fx", default="trader/fx.json")
        p.add_argument("--today", help="YYYY-MM-DD (default: today)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("fx", help="eToro EUR/USD candles -> trader/fx.json")
    p.add_argument("files", nargs="+")
    p.add_argument("--fx", default="trader/fx.json")
    p = sub.add_parser("report", help="open lots in EUR")
    common(p)
    p.add_argument("--lots", action="store_true")
    p = sub.add_parser("sell", help="what a sale would realize")
    common(p)
    p.add_argument("symbol")
    p.add_argument("units", type=float)
    p.add_argument("--price", type=float, help="price in the account currency (default: trader/prices.json)")
    p = sub.add_parser("year", help="the year so far")
    common(p)
    p.add_argument("--year", type=int)
    p = sub.add_parser("harvest", help="allowance and loss proposals")
    common(p)
    p.add_argument("--mode", choices=["allowance", "losses", "both"], default="both")
    p.add_argument("--min-eur", type=float, default=10.0)
    p.add_argument("--write", action="store_true")
    p.add_argument("--orders", default="trader/orders.json")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"fx": cmd_fx, "report": cmd_report, "sell": cmd_sell, "year": cmd_year,
                "harvest": cmd_harvest}[a.cmd](a)
    except SteuerError as e:
        print("steuer.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
