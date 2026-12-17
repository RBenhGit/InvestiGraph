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

## One central keys file

Every tool that uses marketcore reads its API keys from one file outside every
repository: `~/.config/marketcore/.env` (or the path in `MARKETCORE_ENV_FILE`). Keep it
at mode 600.

- `from marketcore.config import load_secrets, get_secret` loads it. Variables already
  in the process environment win; a project `.env` only fills keys the central file
  lacks.
- A few names are spelled differently across apps (`TWELVE_DATA_API_KEY`,
  `TASE_DATA_HUB_API_KEY`, `TASE_HUB_API_KEY`); `load_secrets()` copies the value to
  every spelling.
- `MARKETCORE_CACHE_DIR` in the same file points every tool at one shared cache.
- `python -m marketcore.config` shows the file, its permissions, the cache directory and
  which keys are set. It never prints a value.
- `python -m marketcore.config migrate APP/.env ...` copies API keys (names ending in
  `_API_KEY`, `_TOKEN`, `_SECRET`, plus the known spellings) from app `.env` files into the
  central file with mode 600. A key with different values in two files is not copied and is
  reported as a conflict. It prints key names only and leaves the app files unchanged.
- `python -m marketcore.config set TASE_DATAHUB_API_KEY` asks for one key with hidden input
  and saves it in the central file.

## TASE Data Hub (index lists and members)

`marketcore.sources.tase_datahub.TaseDataHubClient` reads the official index list and an
index's current members from the TASE Data Hub ("Indices - Basic" product), with the key
in `TASE_DATAHUB_API_KEY`. It finds an index by number or by name (`TA-125`,
`ת"א-125`, `TA125`) from the indices list, so index numbers are never hardcoded.

It fails loudly: a refused key, an empty answer or an unknown index raises
`TaseDataHubError`, and nothing falls back to an old list.

Check the setup on the server, without printing the key:

```
python -m marketcore.sources.tase_datahub probe TA-35 TA-125
python -m marketcore.sources.tase_datahub shape /api/v2/basic-indices/indices-list
```

If the probe shows that the components route takes a different form, set
`TASE_DATAHUB_COMPONENTS_PATH` (for example `/v1/basic-indices/index-components-basic/{index_id}/{year}/{month}/{day}`)
or `TASE_DATAHUB_AUTH_PREFIX=Apikey ` in the central file; no code change is needed.
