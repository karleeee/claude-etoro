# claude-etoro

The trader skill pack (`.claude/skills/trader-*`), adapted for eToro.

- The eToro connector (`mcp__etoro__*`) is read only. Never look for or try an order tool. Orders are
  tickets the user places in the eToro app (see `/trader-broker`, Setup E).
- Before planning anything (rebalance, tax, risk, broker), run `/trader-etoro` sync so
  `trader/portfolio.json` matches the live account. Save connector responses verbatim to
  `trader/etoro/` and convert them with `etoro.py`; never retype numbers.
- `"paper": true` in `trader/config.json` means `account: "demo"` on every eToro read.
- `"tax_country": "DE"` means German tax rules: use `trader-tax/steuer.py`, never `lots.py`'s
  US terms, wash sales or harvest. EUR/USD rates come from eToro instrument 1 daily candles.
- `trader/` is the user's account data: git-ignored, never committed, never sent anywhere.
- Scripts are standard-library Python 3.8+. Tests: `python3 -m unittest discover -s tests`.
- House style from the original pack: no em dashes, plain words, "not financial advice" in every
  skill on the order path.
