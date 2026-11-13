# claude-etoro

The [Trader skill pack](https://github.com/Jakeschincariol/trader-skill) by
Jake Schincariol (MIT), set up for an **eToro** account. It has the 11
original Claude skills plus a 12th, `/trader-etoro`, which reads your real
eToro portfolio through the eToro connector so the pack plans against what
you actually hold.

Nothing here can place an order. The eToro connector is read only, so every
order stays a ticket that you place yourself in the eToro app, after
`/trader-risk` passes it and you type yes for that one order.

## Setup

1. Open this repo in Claude Code. The skills sit in `.claude/skills/`, so
   they load as `/trader-etoro`, `/trader-rebalance` and so on.
2. Connect the eToro connector and sign in with eToro (OAuth). Never paste
   keys or passwords into the chat.
3. Copy the config:
   `mkdir -p trader && cp .claude/skills/trader-etoro/config.example.json trader/config.json`.
   `"paper": true` (the default) reads your eToro **virtual** account.
   Set it to `false` yourself to use the real account.
4. For the SEC-based skills (copycat, analyst, news), put your name and
   email in `sec_user_agent` in `trader/config.json`.

`trader/` holds your account data and is git-ignored. Keep it that way.

## The twelve

| command | job | eToro |
| --- | --- | --- |
| `/trader-etoro` | eToro sync | **New.** Turns eToro connector reads into `trader/portfolio.json` (one tax lot per eToro position), `trader/prices.json`, realized trades for tax, instrument ids and eToro minimums. Says which positions to close for a sell. |
| `/trader-copycat` | Reverse Engineer | Unchanged: an investor's 13F as target weights. |
| `/trader-news` | News Monitor | Unchanged. Run it after a sync to watch what you hold. |
| `/trader-budget` | Budget Manager | Unchanged. The eToro config sets `min_order_usd` to 10, eToro's usual minimum. |
| `/trader-pelosi` | Pelosi Tracker | Unchanged. |
| `/trader-analyst` | Earnings Analyst | Unchanged. |
| `/trader-screener` | Stock Screener | Unchanged. |
| `/trader-risk` | Risk Manager | Unchanged. It checks orders against your synced eToro holdings. |
| `/trader-broker` | Order Executor | **eToro mode.** Tickets give the instrument id, the amount at x1 and, for sells, the exact positions to close. They are blocked when an order is under eToro's minimum or not open-able. You place the order in eToro. |
| `/trader-tax` | Tax Optimizer | **German rules** (`"tax_country": "DE"`, the default here): Abgeltungsteuer + Soli (+ Kirchensteuer), Sparer-Pauschbetrag, FIFO, everything in EUR at eToro's EUR/USD rates, the share and other loss pots, Teilfreistellung for ETFs. Proposes filling your allowance and loss sales that cut this year's tax. US rules still there with `"US"`. |
| `/trader-alerts` | Price Alerts | Unchanged. |
| `/trader-rebalance` | Rebalancer | **eToro holdings.** Drift from your live eToro portfolio; sells become positions to close. |

## A typical run

```
/trader-etoro           sync: read the portfolio, write trader/portfolio.json + prices.json
/trader-copycat         or your own targets in trader/targets.json
/trader-etoro           instruments: ids, minimums and prices for targets you don't hold yet
/trader-rebalance       the drift table, then proposals -> trader/orders.json
/trader-tax             German tax: what each sell would realize in EUR (after /trader-etoro history)
/trader-risk            PASS or BLOCK per order
/trader-broker          one ticket, one yes; you place it in eToro; then sync again
```

## What it leaves out

- **Leveraged and short positions** are CFDs on eToro, not shares. Sync
  lists them as skipped; they are not rebalanced or treated as tax lots.
- **Copy-trading positions** follow the trader you copy, so they are left out.
- **Crypto and other eToro accounts** are not part of the stock plan.
- **Tax: Germany or the US only.** German mode covers a private investor's
  shares and funds. It does not compute the Vorabpauschale (enter what was
  taxed), does not track dividends (enter the total), and treats crypto
  separately. eToro withholds no German tax: you declare everything in
  Anlage KAP / KAP-INV. Not tax advice; ask a Steuerberater.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

They run offline. `tests/test_etoro.py` uses made-up eToro responses in
`tests/fixtures/trader-etoro/`, not anyone's account.

## Fine print

Not financial advice. This is software that reads your account and public
data and does arithmetic. You can lose money. Decide for yourself, and talk
to a licensed professional if you need advice.

The original pack is MIT, Copyright (c) 2026 Jake Schincariol (see
`LICENSE`). The eToro changes are under the same licence.
