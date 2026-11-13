#!/usr/bin/env python3
"""eToro adapter for the trader pack. Standard library only.

This script never talks to eToro and never places anything. Claude reads the
account with the eToro connector's read tools, saves each response VERBATIM
to a file, and this script turns those files into the files the rest of the
pack already reads:

  sync         get-my-portfolio-summary pages (includePositions=true), or
               get-my-positions-and-orders pages plus --cash
               -> trader/portfolio.json   cash + every position as a tax lot
               -> trader/prices.json      currentRate for every holding
               -> trader/state/etoro.json instrument ids, account, skipped rows
  history      get-my-trading-history pages
               -> trader/state/tax.json   closed trades as realized sales
  instruments  a get-instruments-overview response
               -> trader/prices.json      prices for instruments you do not hold yet
               -> trader/state/etoro.json eligibility (minimum, tradable, fractional)
  close        which eToro positions to close for a sell of N units

    python3 etoro.py sync trader/etoro/summary-1.json trader/etoro/summary-2.json
    python3 etoro.py history trader/etoro/history-1.json
    python3 etoro.py instruments trader/etoro/instruments.json
    python3 etoro.py close MU 0.5 --method fifo

Every eToro position is one lot: its own open date, units and invested
amount. Only long positions at leverage 1 are real shares; leveraged or short
positions are CFDs, so sync lists them as skipped and leaves them out.
Copy-trading (mirror) positions are left out too: they follow the copied
trader, not your targets.
"""

import argparse
import datetime
import json
import os
import sys

EPS = 1e-9


class EtoroError(Exception):
    pass


# ---------------------------------------------------------------- files

def read_json(path, what, required=True):
    if not path or not os.path.exists(path):
        if required:
            raise EtoroError("no %s at %s" % (what, path))
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError as e:
        raise EtoroError("%s is not valid JSON: %s" % (path, e))


def write_json(path, data):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _f(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _check_response(doc, path):
    if not isinstance(doc, dict):
        raise EtoroError("%s is not an eToro tool response (expected a JSON object)" % path)
    if doc.get("error"):
        raise EtoroError("%s holds a failed call: %s" % (path, doc["error"]))
    code = doc.get("statusCode")
    if code not in (None, 200):
        raise EtoroError("%s holds statusCode %s, not 200; read it again" % (path, code))


def _symbol(market):
    return str((market or {}).get("symbol") or "").upper()


# ---------------------------------------------------------------- sync

def _rows_from_summary(doc):
    """[(symbol, instrumentId, name, currentRate, position)] from portfolio-summary holdings."""
    out = []
    for h in doc.get("holdings") or []:
        m = h.get("market") or {}
        positions = h.get("positions")
        if positions is None:
            raise EtoroError("holding %s has no positions: call get-my-portfolio-summary with "
                             "includePositions=true" % _symbol(m))
        for p in positions:
            out.append((_symbol(m), m.get("instrumentId"), m.get("name"),
                        p.get("currentRate", h.get("currentRate")), p))
    return out


def _rows_from_positions(doc):
    out = []
    for p in ((doc.get("direct") or {}).get("positions") or []):
        m = p.get("market") or {}
        out.append((_symbol(m), m.get("instrumentId"), m.get("name"), p.get("currentRate"), p))
    return out


def has_exchange_suffix(sym):
    """VOD.L, ENR.DE, NEL.OL: listed outside the US, so quotes may be in another currency.
    BRK.B and BF.B are US share classes, not exchanges."""
    head, dot, tail = sym.rpartition(".")
    if not dot or not tail.isalpha():
        return False
    return not (len(tail) == 1 and tail in "ABCDK")  # BRK.B, BF.B, MOG.A: share classes


def collect(docs):
    """Merge pages of one read. Returns dict with rows, cash, currency, as_of, account, mirrors."""
    kind = None
    rows, seen = [], set()
    cash = currency = as_of = account = None
    expected = None
    holdings_seen = set()
    mirrors = 0
    for path, doc in docs:
        _check_response(doc, path)
        this = "summary" if "holdings" in doc else ("positions" if "direct" in doc else None)
        if this is None:
            raise EtoroError("%s is neither get-my-portfolio-summary nor get-my-positions-and-orders" % path)
        if kind and this != kind:
            raise EtoroError("mixed responses: give pages of one tool, not both")
        kind = this
        if account and doc.get("account") and doc["account"] != account:
            raise EtoroError("mixed accounts: %s and %s" % (account, doc["account"]))
        account = doc.get("account") or account
        currency = doc.get("accountCurrency") or currency
        as_of = as_of or doc.get("timestamp") or (doc.get("page") or {}).get("asOf")
        page = doc.get("page") or {}
        if kind == "summary":
            if doc.get("totals"):
                cash = _f(doc["totals"].get("availableCash"))
            if page.get("instrumentCount") is not None:
                expected = int(page["instrumentCount"])
            for h in doc.get("holdings") or []:
                holdings_seen.add((h.get("market") or {}).get("instrumentId"))
            got = _rows_from_summary(doc)
        else:
            if page.get("total") is not None:
                expected = int(page["total"])
            mirrors += sum(len(m.get("positions") or []) for m in (doc.get("mirrors") or []))
            got = _rows_from_positions(doc)
        for r in got:
            pid = r[4].get("positionId")
            if pid in seen:
                continue
            seen.add(pid)
            rows.append(r)
    if kind is None:
        raise EtoroError("no files given")
    have = len(holdings_seen) if kind == "summary" else len(rows) + mirrors
    if expected is not None and have < expected:
        raise EtoroError("only %d of %d %s are in these files: read every page (pass page.next as the "
                         "cursor) and give all of them" % (have, expected,
                                                           "holdings" if kind == "summary" else "positions"))
    return {"kind": kind, "rows": rows, "cash": cash, "currency": currency, "as_of": as_of,
            "account": account, "mirrors": mirrors}


def build(read):
    """portfolio, prices, state from a collected read."""
    by_sym, prices, instruments, skipped = {}, {}, {}, []
    worth, native = {}, {}   # account-currency value and units per symbol, for the price
    for sym, iid, name, rate, p in read["rows"]:
        pid = p.get("positionId")
        lev = _f(p.get("leverage"), 1.0)
        direction = str(p.get("direction") or "long").lower()
        if not sym:
            skipped.append({"positionId": pid, "reason": "no symbol"})
            continue
        if direction != "long" or abs(lev - 1.0) > EPS:
            skipped.append({"symbol": sym, "positionId": pid, "direction": direction, "leverage": lev,
                            "reason": "a %s position at leverage %g is a CFD, not shares you own"
                                      % (direction, lev)})
            continue
        units, invested = _f(p.get("units")), _f(p.get("invested"))
        if units <= EPS:
            continue
        pos = by_sym.setdefault(sym, {"ticker": sym, "shares": 0.0, "lots": [],
                                      "etoro_instrument_id": iid})
        pos["lots"].append({"id": "%s-%s" % (sym, pid), "date": str(p.get("openTime") or "")[:10],
                            "shares": round(units, 6), "cost": round(invested, 2),
                            "etoro_position_id": pid, "open_rate": p.get("openRate")})
        pos["shares"] = round(pos["shares"] + units, 6)
        # currentRate is in the instrument's own currency (EUR for ENR.DE, NOK for NEL.OL);
        # invested + pnl is in the account currency, so the price comes from that.
        w = worth.setdefault(sym, [0.0, 0.0])
        w[0] += invested + _f(p.get("pnl"))
        w[1] += units
        if rate is not None:
            native[sym] = _f(rate)
        instruments[sym] = {"instrumentId": iid, "name": name}
    fx = {}
    for sym, (value, units) in worth.items():
        if units > EPS and value > 0:
            prices[sym] = round(value / units, 6)
        elif sym in native:
            prices[sym] = native[sym]
        if sym in native and prices.get(sym) and abs(native[sym] / prices[sym] - 1) > 0.01:
            fx[sym] = native[sym]
            instruments[sym]["native_currency_quote"] = True
    positions = sorted(by_sym.values(), key=lambda q: q["ticker"])
    for q in positions:
        q["lots"].sort(key=lambda l: (l["date"], str(l["etoro_position_id"])))
    portfolio = {"cash": round(read["cash"], 2) if read["cash"] is not None else None,
                 "positions": positions,
                 "source": "eToro %s account, %s" % (read["account"] or "real", read["as_of"] or "")}
    price_doc = {"as_of": read["as_of"], "source": "etoro",
                 "note": "per-unit value in the account currency, (invested + pnl) / units, from the "
                         "eToro connector", "prices": prices}
    state = {"account": read["account"] or "real", "currency": read["currency"],
             "as_of": read["as_of"], "instruments": instruments, "skipped": skipped,
             "mirror_positions_left_out": read["mirrors"], "native_quotes": fx}
    return portfolio, price_doc, state


def merge_prices(path, new):
    old = read_json(path, "prices", required=False) or {}
    prices = dict(old.get("prices") or {})
    prices.update(new["prices"])
    out = dict(old)
    out.update({k: v for k, v in new.items() if k != "prices"})
    out["prices"] = prices
    return out


def merge_state(path, new):
    old = read_json(path, "eToro state", required=False) or {}
    inst = dict(old.get("instruments") or {})
    for sym, v in (new.get("instruments") or {}).items():
        merged = dict(inst.get(sym) or {})
        merged.update({k: val for k, val in v.items() if val is not None})
        inst[sym] = merged
    out = dict(old)
    out.update({k: v for k, v in new.items() if k != "instruments"})
    out["instruments"] = inst
    return out


def cmd_sync(a):
    docs = [(p, read_json(p, "eToro response")) for p in a.files]
    read = collect(docs)
    if a.cash is not None:
        read["cash"] = float(a.cash)
    if read["cash"] is None:
        raise EtoroError("no cash figure: give a get-my-portfolio-summary page (totals.availableCash) "
                         "or pass --cash")
    portfolio, prices, state = build(read)
    write_json(a.portfolio, portfolio)
    write_json(a.prices, merge_prices(a.prices, prices))
    write_json(a.state, merge_state(a.state, state))
    n_lots = sum(len(p["lots"]) for p in portfolio["positions"])
    print("Synced the eToro %s account as of %s: %d holdings, %d positions (lots), cash %s %.2f."
          % (state["account"], state["as_of"], len(portfolio["positions"]), n_lots,
             state["currency"] or "", portfolio["cash"]))
    if state["currency"] and state["currency"] != "USD":
        print("Note: the account currency is %s. The pack's budget, caps and order sizes are read in "
              "that currency." % state["currency"])
    for s in state["skipped"]:
        print("Skipped %s position %s: %s." % (s.get("symbol", "?"), s.get("positionId"), s["reason"]))
    for sym, rate in sorted(state["native_quotes"].items()):
        print("%s is quoted at %s in its own currency on eToro; priced at %s %s from its value instead."
              % (sym, rate, prices["prices"][sym], state["currency"] or ""))
    if state["mirror_positions_left_out"]:
        print("Left out %d copy-trading position(s): they follow the copied trader."
              % state["mirror_positions_left_out"])
    print("Wrote %s, %s and %s." % (a.portfolio, a.prices, a.state))
    return 0


# ---------------------------------------------------------------- history -> realized

def _day(s):
    return datetime.date.fromisoformat(str(s)[:10])


def _long_term(opened, closed):
    try:
        anniv = opened.replace(year=opened.year + 1)
    except ValueError:
        anniv = opened.replace(year=opened.year + 1, day=28)
    return closed > anniv


def cfd_row(t, sym, direction, lev):
    """A closed CFD (leveraged or short): kept apart from share sales. In Germany its result is
    capital income in the general ("sonstige") pot; US rules treat it differently."""
    gain = round(_f(t.get("netProfit")) - abs(_f(t.get("fees"))), 2)
    return {"date": str(t["closeTime"])[:10], "symbol": sym, "direction": direction, "leverage": lev,
            "opened": str(t.get("openTime") or "")[:10], "invested": _f(t.get("investment")),
            "gain": gain, "fees": round(abs(_f(t.get("fees"))), 2), "source": "etoro",
            "etoro_position_id": t.get("positionId")}


def realized_rows(trades, cfds=None):
    out, skipped = [], []
    for t in trades:
        lev = _f(t.get("leverage"), 1.0)
        direction = str(t.get("direction") or "long").lower()
        sym = _symbol(t.get("market"))
        if t.get("isMirrorTrade"):
            skipped.append((sym, t.get("positionId"), "a copy-trading trade"))
            continue
        if direction != "long" or abs(lev - 1.0) > EPS:
            if cfds is not None:
                cfds.append(cfd_row(t, sym, direction, lev))
            skipped.append((sym, t.get("positionId"), "a %s CFD at leverage %g, kept apart under "
                                                      "cfd_realized" % (direction, lev)))
            continue
        invested = _f(t.get("investment"))
        fees = abs(_f(t.get("fees")))
        proceeds = round(invested + _f(t.get("netProfit")), 2)
        basis = round(invested + fees, 2)
        gain = round(proceeds - basis, 2)
        opened, closed = _day(t["openTime"]), _day(t["closeTime"])
        lt = _long_term(opened, closed)
        out.append({"date": closed.isoformat(), "symbol": sym, "shares": round(_f(t.get("units")), 6),
                    "price": t.get("closeRate"), "proceeds": proceeds, "basis": basis, "gain": gain,
                    "short": 0.0 if lt else gain, "long": gain if lt else 0.0, "wash_disallowed": 0.0,
                    "lots": [{"id": "%s-%s" % (sym, t.get("positionId")), "date": opened.isoformat(),
                              "shares": round(_f(t.get("units")), 6)}],
                    "source": "etoro", "etoro_position_id": t.get("positionId"),
                    "fees": round(fees, 2)})
    return out, skipped


def cmd_history(a):
    trades = []
    for p in a.files:
        doc = read_json(p, "eToro trading history")
        _check_response(doc, p)
        if "trades" not in doc:
            raise EtoroError("%s is not a get-my-trading-history response" % p)
        trades.extend(doc["trades"] or [])
    cfds = []
    rows, skipped = realized_rows(trades, cfds)
    state = read_json(a.tax_state, "tax state", required=False) or {}
    cfd_state = state.setdefault("cfd_realized", [])
    cfd_known = {r.get("etoro_position_id") for r in cfd_state}
    cfd_state.extend(r for r in cfds if r["etoro_position_id"] not in cfd_known)
    cfd_state.sort(key=lambda r: str(r.get("date", "")))
    realized = state.setdefault("realized", [])
    known = {r.get("etoro_position_id") for r in realized if r.get("etoro_position_id") is not None}
    added = [r for r in rows if r["etoro_position_id"] not in known]
    realized.extend(added)
    realized.sort(key=lambda r: str(r.get("date", "")))
    write_json(a.tax_state, state)
    print("Added %d closed eToro trade(s) to %s (%d were already there)."
          % (len(added), a.tax_state, len(rows) - len(added)))
    for sym, pid, why in skipped:
        print("Skipped %s %s: %s." % (sym, pid, why))
    print("Gains here are proceeds minus invested minus eToro's fees. Not tax advice.")
    return 0


# ---------------------------------------------------------------- instruments

def cmd_instruments(a):
    doc = read_json(a.file, "get-instruments-overview response")
    _check_response(doc, a.file)
    prices, inst, unpriced = {}, {}, []
    held = (read_json(a.prices, "prices", required=False) or {}).get("prices") or {}
    synced = ((read_json(a.state, "eToro state", required=False) or {}).get("instruments") or {})
    for i in doc.get("instruments") or []:
        m = i.get("market") or {}
        sym = _symbol(m)
        if not sym:
            continue
        q, e = i.get("quote") or {}, i.get("eligibility") or {}
        # the ask is in the instrument's own currency. Keep sync's account-currency price for
        # what is held, and do not guess a currency for a listing outside the US.
        if q.get("ask") is not None:
            if sym in synced and sym in held:
                pass
            elif has_exchange_suffix(sym) and not a.trust_quotes:
                unpriced.append(sym)
            else:
                prices[sym] = _f(q["ask"])
        inst[sym] = {"instrumentId": m.get("instrumentId"), "name": m.get("name"),
                     "allowOpenPosition": e.get("allowOpenPosition"),
                     "minPositionExposure": e.get("minPositionExposure"),
                     "maxUnitsPerOrder": e.get("maxUnitsPerOrder"),
                     "unitsQuantityType": e.get("unitsQuantityType"),
                     "requiresW8Ben": e.get("requiresW8Ben")}
    as_of = next((((i.get("quote") or {}).get("asOf")) for i in doc.get("instruments") or []), None)
    write_json(a.prices, merge_prices(a.prices, {"as_of": as_of, "source": "etoro",
                                                 "note": "ask prices from the eToro connector",
                                                 "prices": prices}))
    write_json(a.state, merge_state(a.state, {"instruments": inst}))
    for sym in sorted(inst):
        v = inst[sym]
        print("%-8s id %-6s %s, minimum $%s, %s%s" % (
            sym, v["instrumentId"], "tradable" if v["allowOpenPosition"] else "NOT open-able",
            v["minPositionExposure"], v["unitsQuantityType"] or "?",
            "" if prices.get(sym) is None else ", ask %.2f" % prices[sym]))
    for s in doc.get("notFoundSymbols") or []:
        print("Not found on eToro: %s" % s)
    for s in unpriced:
        print("No price written for %s: eToro quotes it in its own currency. Add its price in the "
              "account currency to trader/prices.json, or pass --trust-quotes if it is quoted in that "
              "currency already." % s)
    print("Wrote %s and %s." % (a.prices, a.state))
    return 0


# ---------------------------------------------------------------- close plan

def close_plan(portfolio, symbol, units, method="fifo", ids=None):
    """Which eToro positions to close to sell `units` of `symbol`.
    Returns [{positionId, units, full}] in closing order."""
    sym = symbol.upper()
    lots = []
    for p in (portfolio or {}).get("positions", []):
        if str(p.get("ticker", "")).upper() == sym:
            lots = [l for l in p.get("lots", []) if l.get("etoro_position_id") is not None
                    and _f(l.get("shares")) > EPS]
    if not lots:
        raise EtoroError("no eToro positions for %s in the portfolio; run etoro.py sync first" % sym)
    if method == "specific":
        want = [str(i) for i in (ids or [])]
        lots = [l for l in lots if str(l["etoro_position_id"]) in want or l["id"] in want]
        if not lots:
            raise EtoroError("none of %s are %s positions" % (", ".join(want), sym))
    elif method == "hifo":
        lots.sort(key=lambda l: -(_f(l["cost"]) / _f(l["shares"], 1.0)))
    else:
        lots.sort(key=lambda l: (l.get("date", ""), str(l["etoro_position_id"])))
    left, out = float(units), []
    for l in lots:
        if left <= EPS:
            break
        sh = _f(l["shares"])
        take = min(left, sh)
        out.append({"positionId": l["etoro_position_id"], "opened": l.get("date"),
                    "units": round(take, 6), "of": round(sh, 6), "full": take >= sh - 1e-6})
        left -= take
    if left > 1e-6:
        raise EtoroError("%s positions hold %.6f units, less than %s" % (sym, float(units) - left, units))
    return out


def describe_close(plan):
    lines = []
    for c in plan:
        if c["full"]:
            lines.append("close position %s (opened %s) in full, %s units" % (c["positionId"], c["opened"], c["units"]))
        else:
            lines.append("partially close position %s (opened %s): %s of its %s units"
                         % (c["positionId"], c["opened"], c["units"], c["of"]))
    return lines


def cmd_close(a):
    pf = read_json(a.portfolio, "portfolio (run etoro.py sync)")
    plan = close_plan(pf, a.symbol, a.units, a.method, a.ids)
    if a.json:
        print(json.dumps(plan, indent=2))
    else:
        for l in describe_close(plan):
            print("  " + l)
    return 0


# ---------------------------------------------------------------- CLI

def main(argv=None):
    ap = argparse.ArgumentParser(description="eToro connector responses -> trader/ files. Never places orders.")
    sub = ap.add_subparsers(dest="cmd")
    p = sub.add_parser("sync", help="portfolio pages -> portfolio.json, prices.json")
    p.add_argument("files", nargs="+")
    p.add_argument("--cash", type=float, help="cash, when the files have no totals")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--prices", default="trader/prices.json")
    p.add_argument("--state", default="trader/state/etoro.json")
    p = sub.add_parser("history", help="trading-history pages -> realized sales in tax.json")
    p.add_argument("files", nargs="+")
    p.add_argument("--tax-state", default="trader/state/tax.json")
    p = sub.add_parser("instruments", help="instruments overview -> prices + eligibility")
    p.add_argument("file")
    p.add_argument("--trust-quotes", action="store_true",
                   help="write asks for listings outside the US too (only if they are in the account currency)")
    p.add_argument("--prices", default="trader/prices.json")
    p.add_argument("--state", default="trader/state/etoro.json")
    p = sub.add_parser("close", help="which positions to close for a sell")
    p.add_argument("symbol")
    p.add_argument("units", type=float)
    p.add_argument("--method", choices=["fifo", "hifo", "specific"], default="fifo")
    p.add_argument("--ids", nargs="*", help="position ids or lot ids, with --method specific")
    p.add_argument("--portfolio", default="trader/portfolio.json")
    p.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 1
    try:
        return {"sync": cmd_sync, "history": cmd_history, "instruments": cmd_instruments,
                "close": cmd_close}[a.cmd](a)
    except EtoroError as e:
        print("etoro.py: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
