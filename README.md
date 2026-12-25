# price-sanity-guard

A single-file, dependency-free Python module that sanity-checks an
oracle or DEX price before money-moving logic acts on it. Fail-closed:
a price that cannot be verified sane is rejected with a named reason,
never silently served.

## Why

A real wrong-pair bug priced **USDC at ~$140.89**. The DEX lookup
picked the deepest-liquidity pair returned for USDC without checking
which side of the pair USDC was on; in that pair USDC was merely the
quote currency, so the pair's `priceUsd` described the *other* asset.
Fixing the pair filter stops that specific bug. This guard is the
second line of defence: a known stablecoin priced far from its peg is
upstream / wrong-pair data, never a real price — so even if a caller
fetches the wrong pair, the price does not get through.

## Bands

| Assets | Sane range (USD) |
|---|---|
| USDC, USDbC, DAI, USDT, AUSD, frxUSD, GHO, USDe | $0.90 – $1.10 |
| EURC (tracks EUR/USD, hence wider) | $0.90 – $1.30 |
| BTC, WBTC, ETH, WETH, SOL | within `tolerance` (default 5%) of a caller-supplied `reference_price` |

Band edges are inclusive. A genuine EUR/USD move past $1.30 fails
safe: the price is withheld rather than mispriced.

## Fail-closed semantics

- Missing, unparseable, boolean, NaN, infinite, zero, or negative
  price → rejected, for **every** asset.
- Known stablecoin outside its band → rejected (`out_of_band`).
- Known major with no usable reference price → rejected
  (`missing_reference_price` / `invalid_reference_price`); a major
  outside tolerance of its reference → rejected
  (`outside_tolerance`).
- **Unknown asset** with a valid positive price and no reference
  price → passes through **unverified** (`check_price` returns
  `None`). That is not a claim the price is correct; it mirrors the
  original server behaviour for assets it did not know about. Pass
  `reference_price` to tolerance-check any asset, or register it via
  `address_bands` / `symbol_bands`.

Every rejection is a dict with a named `reason`:
`missing_or_unparseable_price`, `non_finite_price`,
`non_positive_price`, `out_of_band`, `missing_reference_price`,
`invalid_reference_price`, `outside_tolerance`, `invalid_tolerance`.

## Install

No dependencies (stdlib only, Python 3.8+). Copy
`price_sanity_guard.py` into your project, or clone this repo and
import it from the repo root.

## Usage

```python
from price_sanity_guard import check_price, is_sane, guard_error, filter_sane_pairs

check_price("USDC", 1.00022)   # None  -> sane
check_price("USDC", 140.89)    # rejection dict:
# {"symbol": "USDC", "reason": "out_of_band",
#  "rejected_price_usd": 140.89, "sanity_band_usd": [0.9, 1.1],
#  "error_code": "stablecoin_price_sanity"}

is_sane("EURC", 1.08)          # True  (inside the $0.90-$1.30 band)
is_sane("EURC", 1.45)          # False

# Majors need a reference price:
check_price("ETH", 3050.0, reference_price=3000.0)   # None (within 5%)
check_price("ETH", 140.89, reference_price=3000.0)   # outside_tolerance
check_price("ETH", 3000.0)                           # missing_reference_price

# API-style error body, or None when sane:
err = guard_error("USDC", 140.89)
# {"error": "stablecoin price sanity check failed: USDC priced at
#            $140.89 outside the $0.90-$1.10 sanity band
#            (out_of_band); refusing to serve a possibly wrong price
#            (upstream/wrong-pair data)",
#  "asset": "USDC", "symbol": "USDC", "reason": "out_of_band",
#  "rejected_price_usd": 140.89, "sanity_band_usd": [0.9, 1.1],
#  "error_code": "stablecoin_price_sanity"}

# Drop DEX pairs whose priceUsd fails the guard; the reported
# rejection is from the highest-liquidity rejected pair:
pairs = [
    {"priceUsd": "140.89", "liquidity": {"usd": 900000}},
    {"priceUsd": "1.00022", "liquidity": {"usd": 50000}},
]
kept, deepest_rejection = filter_sane_pairs(pairs, "USDC")
# kept == [{"priceUsd": "1.00022", ...}]
# deepest_rejection["rejected_price_usd"] == 140.89
```

### Identifying assets by contract address

Classification is symbol-keyed by default (case-insensitive; aliases
`usd-coin`, `tether`, `dai`, `euro-coin` also resolve). No contract
addresses are baked in. Callers who identify assets by address pass
their own mapping — an address match takes precedence over the
symbol:

```python
bands = {"0xYOUR_TOKEN_ADDRESS": ("USDC", (0.90, 1.10))}
check_price(None, 140.89, address="0xYOUR_TOKEN_ADDRESS",
            address_bands=bands)   # out_of_band
```

`symbol_bands={"MYSTABLE": (0.99, 1.01)}` replaces the default
symbol→band mapping entirely (it does not merge).

## API reference

### `check_price(asset, price, *, address=None, address_bands=None, symbol_bands=None, reference_price=None, tolerance=0.05)`

Returns `None` if the price is sane (or the asset is unknown and
unverified — see above), else a rejection dict:
`{symbol, reason, rejected_price_usd, sanity_band_usd, error_code}`.
`rejected_price_usd` is a float, or `None` when the price was
missing/unparseable/non-finite. `sanity_band_usd` is `[low, high]` or
`None`. `error_code` is `"stablecoin_price_sanity"` for banded
stablecoins, `"price_sanity"` otherwise. `price` may be a number or a
numeric string. `tolerance` is the allowed fractional deviation from
`reference_price` and must be ≥ 0. If `reference_price` is supplied
for any asset, the tolerance check runs in addition to any fixed
band.

### `is_sane(asset, price, **kwargs) -> bool`

`True` iff `check_price(...)` returns `None`. Note the unknown-asset
pass-through: `True` can mean "verified sane" or "not an asset this
guard knows about".

### `guard_error(asset, price, *, asset_key="asset", **kwargs)`

`None` when sane, else an API-style error dict: an `error` message,
the caller's identifier echoed under `asset_key` (the `address` if
one was passed, else `asset`), plus the rejection fields.

### `filter_sane_pairs(pairs, asset, **kwargs)`

Drops pairs whose `priceUsd` fails the guard for `asset`. Returns
`(kept_pairs, deepest_rejection_or_None)`, where the rejection is
from the highest-liquidity (`liquidity.usd`) rejected pair — the pair
a deepest-liquidity picker would otherwise have served. If `kept` is
empty, surface `guard_error(...)` instead of a price.

### Constants

`USD_STABLE_BAND = (0.90, 1.10)`, `EURC_BAND = (0.90, 1.30)`,
`SYMBOL_BANDS`, `ALIASES`, `MAJOR_SYMBOLS`, `DEFAULT_TOLERANCE = 0.05`.

## What this does not do

- Fetch prices or reference prices — you supply both; there are no
  network calls.
- Verify unknown assets (see the pass-through note above).
- Replace a correct pair/oracle selection; it catches absurd results
  when selection goes wrong.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

36 offline tests, including the $140.89 wrong-pair fixture.

## License

MIT — see [LICENSE](LICENSE).
