# marketcore

The shared market-data layer for Ran's Python tools, extracted from InvestiGraph.
It holds everything a tool needs to *get* data, and nothing about how a tool *shows* it.

- `marketcore.sources` — one `DataSource` protocol, a registry, and adapters:
  `twelvedata` (primary, paid, covers TASE via `XTAE`), `yfinance` (free fallback),
  `yahoo_consensus` (analyst estimates) and `fx_rate`.
- `marketcore.template` — the canonical `CompanyFundamentals` / `MetricSeries` / `Money`
  model. Every `Money` carries `(currency, scale)`, so TASE agorot and millions of shekels
  can never be mixed silently. Also TTM and derived metrics.
- `marketcore.cache` — the cache-first disk store for fetched fundamentals.

InvestiGraph is the first consumer. growth-fund-10, Stock Simplifier and
financial_to_exel are planned to move onto it next (see the consolidation plan).

## Use from another project

Until marketcore has its own repository, install it straight from this one:

```sh
uv add "marketcore @ git+https://github.com/RBenhGit/InvestiGraph#subdirectory=packages/marketcore"
```

Credentials come from the environment or a local `.env`: `TWELVEDATA_API_KEY`.

## Metrics kept for other tools

The `twelvedata` adapter also returns `operating_income`, `pretax_income`,
`operating_cash_flow` and `long_term_debt`. No InvestiGraph chart reads them; they are
the raw lines growth-fund-10's screen needs (it applies its own fallback, operating income,
else pretax income, else EBITDA). A gap in one marks the series unavailable without adding
a "Source limits" note to InvestiGraph's page.
