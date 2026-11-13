---
name: trader-tax
description: >-
  Tax Optimizer. Tracks cost-basis lots for every position (FIFO, highest
  cost first, or specific lots), shows unrealized gains and losses by lot with
  short or long term, works out what a sale would realize before you sell,
  finds tax-loss harvesting candidates over a loss threshold, checks the wash
  sale rule (30 days before and after, GOOG and GOOGL as one family), and
  writes harvest sells only as proposals. Not tax advice. Use when the user
  says "what are my gains", "cost basis", "tax lots", "tax-loss harvest",
  "what would selling cost me in tax", "short or long term", "wash sale", or
  before selling anything. With "tax_country": "DE" it applies German rules
  instead (steuer.py): Abgeltungsteuer, Soli and Kirchensteuer, the
  Sparer-Pauschbetrag, FIFO, every amount in EUR, the share and other loss
  pots, Teilfreistellung for ETFs, Vorabpauschale; for "Steuern",
  "Abgeltungsteuer", "Freibetrag ausschoepfen", "Verlustverrechnung".
argument-hint: "[ticker]"
---

# trader-tax

The Tax Optimizer does the arithmetic on the user's lots so nobody sells
blind. It never decides what is right for the user's taxes. **This is not tax
advice**: a tax professional decides what applies to them. Say that once,
early, in every answer that uses this skill.

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/lots.py" report --lots              # every lot, gain or loss, term
python3 "${CLAUDE_SKILL_DIR}/lots.py" sell KO 2 --price 90.11    # what a sale would realize (FIFO)
python3 "${CLAUDE_SKILL_DIR}/lots.py" sell KO 2 --method specific --lots KO-2
python3 "${CLAUDE_SKILL_DIR}/lots.py" harvest --min-loss 100     # candidates, with wash-sale checks
python3 "${CLAUDE_SKILL_DIR}/lots.py" harvest --min-loss 100 --write
python3 "${CLAUDE_SKILL_DIR}/lots.py" wash KO                    # is buying KO today a wash sale?
```

## Which rules: check `tax_country` first

Read `trader/config.json`. If `"tax_country": "DE"` (this project's eToro
example config), use **`steuer.py`** and the German section below for
everything: never `lots.py`'s terms, wash-sale checks or `harvest`, which are
US rules. With no `tax_country`, or `"US"`, use `lots.py` as described next.
If the user is taxed somewhere else, say this tool does not cover that
country.

## What it reads and writes

| file | what |
| --- | --- |
| `trader/portfolio.json` | positions with lots: `{"id", "date", "shares", "cost"}` (cost = total basis); shape: `portfolio.example.json` here |
| `trader/prices.json` | current prices (trader-alerts: `alerts.py quote --holdings --write`) |
| `trader/orders.json` | planned buys count for wash sales; `harvest --write` replaces it with sell proposals |
| `trader/state/tax.json` | the realized sales it logs with `sell --record` |

On eToro (this project's default), `/trader-etoro` sync writes the lots: every
eToro position is one lot, with its open date, units and invested amount, and
`/trader-etoro` history adds closed eToro trades to `trader/state/tax.json` so
the wash-sale check sees recent loss sales. Elsewhere, lots come from the fills
trader-broker records (`ticket.py fill`), or from the user's broker statement. If a position has shares but no lots, ask for the
purchase dates and costs. Never invent a cost basis.

## The rules it applies (US federal, arithmetic only)

- **Term**: long term if sold more than one year after the purchase date,
  otherwise short term. `report --lots` shows the date each lot turns long term.
- **Lot methods**: `fifo` (oldest first, what most brokers do by default),
  `hifo` (highest cost first) and `specific` (named lots). The order sent to
  the broker does not carry lot ids: to sell specific lots the user must
  choose them in the broker's own tax-lot setting, or the broker uses its
  default method.
- **On eToro, specific lots are real.** Each lot is an eToro position, and the
  user closes positions, not anonymous shares. A `specific` or `hifo` plan is
  carried out by closing those positions (`etoro.py close SYMBOL UNITS --method
  hifo`). Leveraged and short positions are CFDs, not in the lots; their tax
  treatment differs by country, so do not fold them in.
- **eToro outside the US.** These are US federal rules. Many eToro users are
  taxed elsewhere (UK share pooling and the 30-day rule, for example, work
  differently). Ask where the user is taxed and say plainly when these rules
  do not apply.
- **Wash sale**: a loss is disallowed to the extent the same or a
  substantially identical stock is bought within 30 days before or after the
  sale. The tool checks the other lots still held, planned buys in
  `trader/orders.json` and the loss sales it has logged. It cannot see an IRA,
  a spouse's account or another broker, and those count too. Say so.

## Steps

1. Refresh prices, then `lots.py report --lots`. Show gains and losses by
   stock, and which lots are short or long term.
2. Before any sell (rebalance, a stop, a change of mind), run `lots.py sell`
   with the planned shares and method and show what it would realize.
3. For harvesting: `lots.py harvest --min-loss 100` (and `--min-pct` if the
   user wants a percent threshold). For each candidate show the estimated
   loss, short and long term split, any wash-sale conflict, and the first day
   they could buy it back. Candidates with a conflict are not proposed.
4. Only if the user wants proposals: `harvest --write`, then `/trader-risk`,
   then `/trader-broker`, one yes per order.
5. After a sale fills, `lots.py sell ... --record` updates the lots and logs
   the realized result for the year.

## Example: the reel's portfolio

The copy portfolio bought on 2026-10-13 (AAPL $1,250, AXP $1,119, GOOGL $823,
KO $708, BAC $600) has one lot per stock, all short term until 2027-10-14.
If BAC later trades below its $600 basis, `harvest --min-loss 25` lists the
BAC-1 lot with its loss and "do not buy BAC again before" a date 31 days
after the sale. If the user also has a BAC buy planned in `trader/orders.json`,
it flags a wash sale instead of proposing the sell.

## German rules (`"tax_country": "DE"`)

```bash
python3 "${CLAUDE_SKILL_DIR}/steuer.py" fx trader/etoro/eurusd.json   # EUR/USD rates first
python3 "${CLAUDE_SKILL_DIR}/steuer.py" report --lots                 # open lots in EUR
python3 "${CLAUDE_SKILL_DIR}/steuer.py" sell MU 0.5                   # FIFO result + effect on the year
python3 "${CLAUDE_SKILL_DIR}/steuer.py" year                          # pots, allowance, estimated tax
python3 "${CLAUDE_SKILL_DIR}/steuer.py" harvest --mode allowance      # fill the Pauschbetrag
python3 "${CLAUDE_SKILL_DIR}/steuer.py" harvest --mode losses --write # losses that cut this year's tax
```

What it applies (private investor; shares and funds bought after 2008):

- **Abgeltungsteuer** 25 % plus 5.5 % Soli on it, plus Kirchensteuer if
  `de.church_tax_pct` is 8 or 9 (then tax = income / (4 + k)). It does give
  an estimated amount here, because the flat rate makes it plain arithmetic.
- **Sparer-Pauschbetrag** `de.allowance_eur`: 1,000 EUR, 2,000 EUR for a
  joint return (Zusammenveranlagung). Ask which applies.
- **No holding period** for shares and funds: no short or long term.
- **FIFO is the law** (par. 20 (4) EStG): the oldest units count as sold,
  whichever eToro position is closed. `sell` and `harvest` always use FIFO,
  and their orders name the oldest positions so the eToro ticket closes
  those. `year` flags a past eToro close that did not follow FIFO.
- **EUR for everything.** Cost at the EUR/USD rate of the buy day, proceeds
  at the rate of the sell day, so a dollar gain can be a euro loss. Rates
  come from eToro's EUR/USD candles (see below), not the ECB.
- **Two loss pots.** Losses from selling shares offset only gains from
  shares; other losses (ETFs, funds) offset any capital income. Leftovers
  carry forward (`de.carryforward_eur`, from last year's Verlustbescheinigung
  or tax assessment). The share-loss restriction is under review at the
  Federal Constitutional Court; until it rules, it applies.
- **Teilfreistellung** for funds: equity fund (aktienfonds) 30 % of gains
  and losses tax free, mixed fund 15 %, real estate fund 60 %, foreign real
  estate 80 %. Instruments are typed from eToro's name (ETF, UCITS, iShares,
  Vanguard and so on become aktienfonds). Show the user the guesses `report`
  prints and set `de.asset_types` for anything wrong (a bond ETF is
  `sonstiger_fonds`, 0 %).
- **Vorabpauschale** on accumulating funds is taxed every January and
  lowers the gain when you sell. The tool does not compute it (it needs the
  Basiszins and start-of-year values); put the amounts already taxed in
  `de.vorabpauschale_eur` per ticker and the sale gain is reduced pro rata.
- **No wash-sale rule.** Selling and buying back is possible. If the user
  plans to rebuy the same day, suggest asking a Steuerberater.
- **Crypto** is a private sale (par. 23 EStG): tax free after one year,
  otherwise the personal income-tax rate with a 1,000 EUR Freigrenze. It is
  shown apart and kept out of the Abgeltungsteuer estimate.
- **CFDs** (leveraged or short eToro positions) are capital income in the
  general pot, with no Teilfreistellung. `/trader-etoro` history keeps them
  under `cfd_realized` in `trader/state/tax.json`, and `year` counts them
  (converted at the close date). They are never lots and never proposed.
- **Dividends and interest** are not in the trade history: put this year's
  total (after Teilfreistellung for fund distributions) in
  `de.other_income_eur`. US dividends have 15 % US tax withheld, which is
  credited in the return.

eToro is a foreign broker: it withholds no German tax and a
Freistellungsauftrag does not apply. Everything goes in the return:
Anlage KAP (and Anlage KAP-INV for funds). Say so when it matters.

### EUR/USD rates

Before `report`, `sell`, `year` or `harvest`, `trader/fx.json` must cover
every buy date. Count the days from the oldest lot or sale to today, then
call `execute-read` with path
`/api/v1/market-data/instruments/1/history/candles/desc/OneDay/<days + 10>`
(instrument 1 is EUR/USD; at most 1000). Save the response verbatim to
`trader/etoro/eurusd.json` and run `steuer.py fx` on it. For lots older than
1000 days, add a second read with weekly candles only if the user accepts
the lower precision. An account in EUR needs no rates.

### German steps

1. `/trader-etoro` sync and history, then the EUR/USD rates.
2. `steuer.py year`: what is realized this year, the allowance left, the
   estimated tax, losses carried in each pot.
3. Before any sell: `steuer.py sell SYMBOL UNITS`.
4. Harvest, two different jobs:
   - **allowance** (Freibetrag ausschoepfen): late in the year, if
     allowance is left, sell enough of a winner (FIFO) to realize that much
     taxable gain tax free, and buy it back. Nothing is saved now; the
     higher cost basis means less tax later. It writes the sell and the
     buy-back.
   - **losses**: only proposed when they cut this year's tax (there are
     gains above the allowance in a pot the loss can offset). A share loss
     against fund gains is not proposed: it would only carry forward.
5. Only if the user wants them: `--write`, then `/trader-risk`, then
   `/trader-broker`, one yes per order. Place the sell before the buy-back.

## What it never does

It never files anything, never gives a tax rate or a tax bill, never tells
the user what they owe, never places an order, and never proposes a harvest
that it can see would be a wash sale.

## Safety

- Not tax advice, and education and tooling, not financial advice. Check with a tax professional
  (in Germany, a Steuerberater or Lohnsteuerhilfeverein).
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
