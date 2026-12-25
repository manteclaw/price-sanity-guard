"""Fail-closed price sanity guard for oracle / DEX prices.

Reject absurd prices before money-moving logic acts on them.

Motivating bug: a DEX pair lookup that picked the deepest-liquidity
pair without checking which side of the pair the queried asset was on
priced USDC at ~$140.89 -- that was the *other* asset's price (USDC
was merely the quote currency in that pair). A known stablecoin
priced far from its peg is upstream / wrong-pair data, never a real
price to serve. This guard is the second line of defence: even if a
caller fetches the wrong pair, the price does not get through.

Rules
-----
- Known USD stablecoins must price within $0.90-$1.10.
- EURC tracks EUR/USD, so its band is wider: $0.90-$1.30. A genuine
  EUR/USD move past $1.30 fails safe (withheld, not mispriced).
- Known majors (BTC, ETH, SOL and wrapped variants) are checked
  against a caller-supplied reference price within a tolerance
  (default 5%). A major with no usable reference price fails closed:
  it cannot be verified sane.
- A missing, unparseable, non-finite (NaN/inf), zero, or negative
  price fails closed for every asset.
- An unknown asset with a valid positive price and no reference
  price passes through unverified (``check_price`` returns ``None``).
  That mirrors the original server behaviour for assets it did not
  know about -- it is *not* a claim that the price is correct. Pass
  ``reference_price`` to tolerance-check any asset, known or not, or
  register it via ``address_bands`` / a custom ``symbol_bands``.

Classification is symbol-keyed by default. Callers who identify
assets by contract address can pass ``address_bands`` mapping an
address to ``(symbol, (low, high))``; no addresses are baked in.
An address match takes precedence over the symbol.

Stdlib only. No network access: this module only judges a price you
already fetched.
"""

from __future__ import annotations

import math
from typing import Mapping, Optional, Sequence, Tuple

__all__ = [
    "USD_STABLE_BAND",
    "EURC_BAND",
    "SYMBOL_BANDS",
    "ALIASES",
    "MAJOR_SYMBOLS",
    "DEFAULT_TOLERANCE",
    "check_price",
    "is_sane",
    "guard_error",
    "filter_sane_pairs",
]

Band = Tuple[float, float]

USD_STABLE_BAND: Band = (0.90, 1.10)
EURC_BAND: Band = (0.90, 1.30)

# Canonical symbol -> sanity band (USD). Lookup is case-insensitive.
SYMBOL_BANDS: Mapping[str, Band] = {
    "USDC": USD_STABLE_BAND,
    "USDbC": USD_STABLE_BAND,
    "DAI": USD_STABLE_BAND,
    "USDT": USD_STABLE_BAND,
    "AUSD": USD_STABLE_BAND,
    "frxUSD": USD_STABLE_BAND,
    "GHO": USD_STABLE_BAND,
    "USDe": USD_STABLE_BAND,
    "EURC": EURC_BAND,
}

# Alternate identifiers (e.g. price-API ids) -> canonical symbol.
ALIASES: Mapping[str, str] = {
    "usd-coin": "USDC",
    "tether": "USDT",
    "dai": "DAI",
    "euro-coin": "EURC",
}

# Assets with no fixed peg: sane only relative to a reference price.
MAJOR_SYMBOLS = frozenset({"BTC", "WBTC", "ETH", "WETH", "SOL"})

DEFAULT_TOLERANCE = 0.05  # 5% either side of the reference price

def _parse_price(price) -> Optional[float]:
    """Float value of `price`, or None if missing/unparseable.

    Numeric strings are accepted (DEX APIs commonly return prices as
    strings). Booleans are rejected even though ``float(True) == 1.0``.
    """
    if price is None or isinstance(price, bool):
        return None
    try:
        return float(price)
    except (TypeError, ValueError):
        return None


def _resolve_band(asset, address, address_bands, symbol_bands):
    """(symbol, band) for the asset, or (None, None) if not banded.

    Address registration wins over symbol classification, so a caller
    can pin a specific contract to a band (or override the default
    band for its symbol) without this module embedding addresses.
    """
    if address and address_bands:
        entry = address_bands.get(str(address).lower())
        if entry is None:
            # Tolerate caller maps keyed with mixed-case addresses.
            for key, value in address_bands.items():
                if str(key).lower() == str(address).lower():
                    entry = value
                    break
        if entry is not None:
            symbol, band = entry
            return symbol, (float(band[0]), float(band[1]))
    bands = SYMBOL_BANDS if symbol_bands is None else symbol_bands
    lookup = {name.lower(): name for name in bands}
    key = str(asset or "").strip().lower()
    canonical = ALIASES.get(key)
    if canonical is not None and canonical.lower() in lookup:
        name = lookup[canonical.lower()]
        return name, bands[name]
    if key in lookup:
        name = lookup[key]
        return name, bands[name]
    return None, None


def _rejection(symbol, reason, rejected_price, band, error_code):
    return {
        "symbol": symbol,
        "reason": reason,
        "rejected_price_usd": rejected_price,
        "sanity_band_usd": [band[0], band[1]] if band else None,
        "error_code": error_code,
    }


def check_price(asset, price, *, address=None, address_bands=None,
                symbol_bands=None, reference_price=None,
                tolerance=DEFAULT_TOLERANCE):
    """Judge one price. Returns None if sane, else a rejection dict.

    Parameters
    ----------
    asset:
        Symbol or known alias (e.g. ``"USDC"``, ``"usd-coin"``,
        ``"ETH"``). Case-insensitive. May be None/unknown when
        ``address`` + ``address_bands`` identify the asset.
    price:
        The candidate USD price (number or numeric string).
    address, address_bands:
        Optional contract address and caller-supplied mapping of
        address -> ``(symbol, (low, high))``. Takes precedence over
        symbol classification.
    symbol_bands:
        Optional replacement for the default ``SYMBOL_BANDS`` mapping
        (symbol -> ``(low, high)``).
    reference_price:
        Reference USD price for tolerance checking. Required for
        known majors; if supplied for any asset it is checked in
        addition to any fixed band.
    tolerance:
        Allowed fractional deviation from ``reference_price``
        (0.05 = 5%). Must be >= 0.

    Rejection dict keys: ``symbol``, ``reason`` (named, see below),
    ``rejected_price_usd`` (float, or None when the price was
    missing/unparseable/non-finite), ``sanity_band_usd``
    (``[low, high]`` or None), ``error_code``
    (``"stablecoin_price_sanity"`` for banded stablecoins,
    ``"price_sanity"`` otherwise).

    Reasons: ``missing_or_unparseable_price``, ``non_finite_price``,
    ``non_positive_price``, ``out_of_band``,
    ``missing_reference_price``, ``invalid_reference_price``,
    ``outside_tolerance``, ``invalid_tolerance``.

    Unknown asset + valid positive price + no reference price
    returns None (pass-through, unverified -- see module docstring).
    """
    if tolerance is None or _parse_price(tolerance) is None \
            or not math.isfinite(float(tolerance)) or float(tolerance) < 0:
        return _rejection(str(asset) if asset else None,
                          "invalid_tolerance", _parse_price(price),
                          None, "price_sanity")
    tolerance = float(tolerance)

    symbol, band = _resolve_band(asset, address, address_bands,
                                 symbol_bands)
    display = symbol or (str(asset).strip() if asset else None)
    error_code = "stablecoin_price_sanity" if band else "price_sanity"

    p = _parse_price(price)
    if p is None:
        return _rejection(display, "missing_or_unparseable_price",
                          None, band, error_code)
    if not math.isfinite(p):
        return _rejection(display, "non_finite_price", None, band,
                          error_code)
    if p <= 0:
        return _rejection(display, "non_positive_price", p, band,
                          error_code)

    if band is not None:
        lo, hi = band
        if not lo <= p <= hi:
            return _rejection(display, "out_of_band", p, band,
                              error_code)

    is_major = str(asset or "").strip().upper() in MAJOR_SYMBOLS
    if reference_price is not None or (is_major and band is None):
        ref = _parse_price(reference_price)
        if ref is None:
            return _rejection(display, "missing_reference_price", p,
                              band, error_code)
        if not math.isfinite(ref) or ref <= 0:
            return _rejection(display, "invalid_reference_price", p,
                              band, error_code)
        lo, hi = ref * (1.0 - tolerance), ref * (1.0 + tolerance)
        if not lo <= p <= hi:
            return _rejection(display, "outside_tolerance", p,
                              (lo, hi), error_code)

    return None


def is_sane(asset, price, **kwargs) -> bool:
    """True iff ``check_price(asset, price, **kwargs)`` is None.

    Note the unknown-asset pass-through: True can mean "verified
    sane" or "not an asset this guard knows about". Use
    ``check_price`` directly if the distinction matters.
    """
    return check_price(asset, price, **kwargs) is None


def guard_error(asset, price, *, asset_key="asset", **kwargs):
    """Honest error dict for a rejected price, or None when sane.

    Shape mirrors a typical JSON API error body::

        {"error": "stablecoin price sanity check failed: USDC priced
                   at $140.89 outside the $0.90-$1.10 sanity band; "
                   "refusing to serve a possibly wrong price "
                   "(upstream/wrong-pair data)",
         "error_code": "stablecoin_price_sanity",
         "asset": "USDC", "symbol": "USDC", "reason": "out_of_band",
         "rejected_price_usd": 140.89,
         "sanity_band_usd": [0.9, 1.1]}

    ``asset_key`` names the field echoing the caller's identifier
    (e.g. ``"token"`` or ``"coin"``); the echoed value is ``address``
    when one was passed in ``kwargs``, else ``asset``.
    """
    rej = check_price(asset, price, **kwargs)
    if rej is None:
        return None
    symbol = rej["symbol"] or asset
    band = rej["sanity_band_usd"]
    band_text = (f"the ${band[0]:.2f}-${band[1]:.2f} sanity band"
                 if band else "the sanity check")
    kind = "stablecoin price" if rej["error_code"] == \
        "stablecoin_price_sanity" else "price"
    return {
        "error": (
            f"{kind} sanity check failed: {symbol} priced at "
            f"${rej['rejected_price_usd']} outside {band_text} "
            f"({rej['reason']}); refusing to serve a possibly wrong "
            f"price (upstream/wrong-pair data)"),
        asset_key: kwargs.get("address") or asset,
        **rej,
    }


def filter_sane_pairs(pairs: Sequence[Mapping], asset, **kwargs):
    """Drop DEX pairs whose ``priceUsd`` fails the guard for `asset`.

    Returns ``(kept_pairs, deepest_rejection_or_None)`` where the
    rejection reported is from the highest-liquidity rejected pair
    (``liquidity.usd``), i.e. the pair a deepest-liquidity picker
    would otherwise have served. If every pair is rejected, kept is
    empty and the caller should surface ``guard_error`` instead of a
    price. Extra ``kwargs`` are forwarded to ``check_price``.
    """
    kept, rejected = [], []
    for pair in pairs:
        rej = check_price(asset, pair.get("priceUsd"), **kwargs)
        if rej:
            rejected.append((pair, rej))
        else:
            kept.append(pair)
    if not rejected:
        return kept, None

    def _liquidity(pair_rej):
        try:
            return float((pair_rej[0].get("liquidity") or {})
                         .get("usd") or 0)
        except (TypeError, ValueError):
            return 0.0

    deepest = max(rejected, key=_liquidity)
    return kept, deepest[1]
