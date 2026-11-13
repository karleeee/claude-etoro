---
name: trader-etoro
description: >-
  eToro account sync. Reads the user's eToro account with the eToro
  connector's read-only tools (get-my-portfolio-summary,
  get-my-trading-history, get-instruments-overview), saves each response
  verbatim, and turns it into the files the rest of the trader pack reads:
  trader/portfolio.json (cash plus every eToro position as a tax lot),
  trader/prices.json (live eToro rates) and trader/state/tax.json (closed
  trades as realized sales, for wash sales). Also says exactly which eToro
  positions to close for a sell. Use when the user says "sync eToro", "load
  my eToro portfolio", "what do I hold on eToro", "rebalance my eToro
  account", "tax-loss harvest on eToro", before /trader-rebalance,
  /trader-tax, /trader-risk or /trader-broker with "broker": "etoro", and
  after the user places an order in the eToro app.
argument-hint: "[sync | history | instruments | close]"
---

# trader-etoro

The bridge between the user's eToro account and the trader pack. The eToro
connector (`mcp__etoro__*`) is **read only**: it has no tool that places,
changes or closes anything, and this skill never looks for one. Claude reads,
`etoro.py` converts, the other skills plan, and the user places any order
themselves in the eToro app.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/etoro.py" sync trader/etoro/summary-1.json [more pages]
python3 "${CLAUDE_SKILL_DIR}/etoro.py" history trader/etoro/history-1.json [more pages]
python3 "${CLAUDE_SKILL_DIR}/etoro.py" instruments trader/etoro/instruments.json
python3 "${CLAUDE_SKILL_DIR}/etoro.py" close AAPL 2.5 --method fifo
```

## Which account

`"paper": true` in `trader/config.json` (the default here) means the eToro
**virtual (demo)** account: pass `account: "demo"` to every read tool.
`"paper": false` means the real account (`account: "real"`). Never switch
it for the user. If the demo account is empty, say so; do not quietly read
the real one instead.

## Steps: sync

1. Call `get-my-portfolio-summary` with `account` set as above,
   `includePositions: true`, `includeLogos: false`,
   `includeCopiedTraders: false`, and **no limit**, so every holding comes
   back in one answer. If `page.complete` is false, keep calling with
   `cursor: page.next` and save every page.
2. Save each response exactly as it came back, with the Write tool, to
   `trader/etoro/summary-1.json`, `summary-2.json`, and so on. Do not edit,
   trim or retype the numbers.
3. Run `etoro.py sync` on all the pages. It refuses a read with a missing
   page or a failed call (statusCode 0 or 429 is never an empty account).
4. Tell the user what it printed: holdings, positions, cash, and anything
   it skipped and why.

`trader/portfolio.json` then has, per stock, one lot per eToro position:
id `SYMBOL-positionId`, the open date, the units and the invested amount.
`cash` is `totals.availableCash`, the part they can spend.

## What sync leaves out, and why

- **Leveraged or short positions** (leverage above x1, or direction short).
  On eToro these are CFDs, not shares the user owns: no cost basis in the
  share sense, overnight fees, and the pack does not trade them. They are
  listed under `skipped` in `trader/state/etoro.json`.
- **Copy-trading (mirror) positions.** They follow the copied trader, not
  the user's targets, and close with the copy, not one by one.
- **Crypto and other accounts** outside the Trading account
  (`get-my-balances` shows them). Crypto can not fund a stock trade.

If the account currency is not USD, the pack's dollar figures are read in
that currency. Say so.

## Steps: history (for trader-tax)

1. Call `get-my-trading-history` with the same account, `pageSize: 200`
   and `minDate` 31 or more days back (for a full tax year, January 1; for
   wide ranges go a quarter at a time, the upstream call can time out).
   Page while `hasMore` is true. Save each page verbatim.
2. Run `etoro.py history` on them. Closed long x1 trades go into
   `trader/state/tax.json` as realized sales (gain = proceeds minus
   invested minus eToro's fees), short or long term by date, deduplicated
   by position id. trader-tax's wash-sale check then sees loss sales the
   user made on eToro.

For German tax (`"tax_country": "DE"`), trader-tax also needs EUR/USD
rates for every buy date: see "EUR/USD rates" in trader-tax's SKILL.md
(eToro instrument 1, daily candles, `steuer.py fx`).

## Steps: instruments (before buying something new)

Rebalance and budget need a price for every target, and the broker ticket
needs eToro's instrument id and minimum. Call `get-instruments-overview`
with every target ticker in ONE call (up to 100), save it, then run
`etoro.py instruments`. It records `allowOpenPosition`,
`minPositionExposure` and whole or fractional units, and writes the ask as
the price. Tickers eToro does not list come back under "Not found".

## Steps: close (for a sell)

eToro does not sell "shares of AAPL"; it closes positions, fully or
partially. `etoro.py close SYMBOL UNITS` says which: `fifo` (oldest first,
the default), `hifo` (highest cost first) or `specific --ids POSITIONID`.
Because each eToro position is its own lot, the lot trader-tax planned on is
the one the user actually closes. trader-broker prints the same FIFO plan on
a sell ticket.

## After the user places an order

Record the result with trader-broker (`ticket.py result`), then sync again.
The new position shows up as a new lot; a closed one drops out. Do not
record fills by hand with `ticket.py fill` when sync can read them.

## What it never does

It never places, closes or changes anything on eToro, never asks for eToro
passwords or API keys (the connector signs in with eToro's own OAuth), never
reads the real account when the config says demo, and never edits the saved
responses before converting them.

## Safety

- Education and tooling, not financial advice. Holdings and prices come from eToro; check anything
  that matters in the eToro app before acting.
- Paper first: `"paper": true` reads the eToro virtual account. Going real is the user's own decision.
- Nothing in this pack places an order. On eToro the user places every order themselves, and only
  after trader-risk passed that exact order today and they typed an explicit yes for that one order.
- No leverage, short selling, options or copy trading. Every ticket here is x1, long, no stop unless the
  user adds one.
- Saved responses in `trader/etoro/` hold the user's account data. `trader/` is git-ignored here; never
  commit it or paste it anywhere outside this project.
