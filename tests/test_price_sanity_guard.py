"""Offline tests for price_sanity_guard. Run from the repo root:

    python3 -m unittest discover -s tests -v
"""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from price_sanity_guard import (  # noqa: E402
    EURC_BAND,
    USD_STABLE_BAND,
    check_price,
    filter_sane_pairs,
    guard_error,
    is_sane,
)


class WrongPairBugTest(unittest.TestCase):
    """The motivating incident: a wrong-pair DEX lookup priced USDC
    at ~$140.89 (the quote-side asset's price). Must be rejected."""

    def test_usdc_at_140_89_rejected_with_named_reason(self):
        rej = check_price("USDC", 140.89)
        self.assertIsNotNone(rej)
        self.assertEqual(rej["reason"], "out_of_band")
        self.assertEqual(rej["symbol"], "USDC")
        self.assertEqual(rej["rejected_price_usd"], 140.89)
        self.assertEqual(rej["sanity_band_usd"], [0.90, 1.10])
        self.assertEqual(rej["error_code"], "stablecoin_price_sanity")

    def test_wrong_pair_string_price_also_rejected(self):
        # DEX APIs return priceUsd as a string.
        rej = check_price("USDC", "140.89")
        self.assertIsNotNone(rej)
        self.assertEqual(rej["reason"], "out_of_band")

    def test_guard_error_shape_for_wrong_pair(self):
        err = guard_error("USDC", 140.89)
        self.assertEqual(err["error_code"], "stablecoin_price_sanity")
        self.assertIn("USDC", err["error"])
        self.assertIn("$0.90-$1.10", err["error"])
        self.assertEqual(err["asset"], "USDC")


class UsdStableBandTest(unittest.TestCase):
    def test_usdc_1_00022_passes(self):
        self.assertIsNone(check_price("USDC", 1.00022))

    def test_usdt_and_dai_in_band_pass(self):
        self.assertIsNone(check_price("USDT", 0.999))
        self.assertIsNone(check_price("DAI", 1.001))

    def test_band_edges_are_inclusive(self):
        self.assertIsNone(check_price("USDC", 0.90))
        self.assertIsNone(check_price("USDC", 1.10))

    def test_just_outside_band_fails(self):
        self.assertEqual(check_price("USDC", 0.8999)["reason"],
                         "out_of_band")
        self.assertEqual(check_price("USDT", 1.1001)["reason"],
                         "out_of_band")

    def test_symbol_lookup_case_insensitive_and_aliases(self):
        self.assertIsNone(check_price("usdc", 1.0))
        self.assertIsNone(check_price("usd-coin", 1.0))
        self.assertEqual(check_price("tether", 2.0)["symbol"], "USDT")
        self.assertEqual(check_price("dai", 0.5)["reason"],
                         "out_of_band")

    def test_other_known_usd_stables_banded(self):
        for symbol in ("USDbC", "AUSD", "frxUSD", "GHO", "USDe"):
            self.assertIsNone(check_price(symbol, 1.0), symbol)
            self.assertIsNotNone(check_price(symbol, 5.0), symbol)

    def test_band_constants(self):
        self.assertEqual(USD_STABLE_BAND, (0.90, 1.10))
        self.assertEqual(EURC_BAND, (0.90, 1.30))


class EurcBandTest(unittest.TestCase):
    def test_eurc_in_wider_band_passes(self):
        self.assertIsNone(check_price("EURC", 1.08))
        self.assertIsNone(check_price("EURC", 1.30))
        self.assertIsNone(check_price("euro-coin", 0.90))

    def test_eurc_outside_band_fails(self):
        self.assertEqual(check_price("EURC", 1.31)["reason"],
                         "out_of_band")
        self.assertEqual(check_price("EURC", 0.89)["reason"],
                         "out_of_band")
        self.assertEqual(check_price("EURC", 140.89)["sanity_band_usd"],
                         [0.90, 1.30])


class MajorToleranceTest(unittest.TestCase):
    def test_major_within_tolerance_passes(self):
        self.assertIsNone(
            check_price("ETH", 3050.0, reference_price=3000.0))
        self.assertIsNone(
            check_price("BTC", 97000.0, reference_price=100000.0))

    def test_major_outside_tolerance_fails(self):
        rej = check_price("ETH", 140.89, reference_price=3000.0)
        self.assertEqual(rej["reason"], "outside_tolerance")
        self.assertEqual(rej["error_code"], "price_sanity")
        rej = check_price("ETH", 3300.0, reference_price=3000.0)
        self.assertEqual(rej["reason"], "outside_tolerance")

    def test_custom_tolerance(self):
        self.assertIsNone(check_price(
            "ETH", 3300.0, reference_price=3000.0, tolerance=0.10))
        self.assertIsNotNone(check_price(
            "ETH", 3300.0, reference_price=3000.0, tolerance=0.09))

    def test_major_without_reference_fails_closed(self):
        rej = check_price("ETH", 3000.0)
        self.assertEqual(rej["reason"], "missing_reference_price")

    def test_invalid_reference_fails_closed(self):
        for bad in (0, -1, float("nan"), float("inf"), "soon"):
            rej = check_price("ETH", 3000.0, reference_price=bad)
            self.assertIn(rej["reason"],
                          ("invalid_reference_price",
                           "missing_reference_price"), bad)

    def test_reference_check_applies_to_any_asset(self):
        self.assertIsNone(check_price(
            "SOMECOIN", 10.2, reference_price=10.0))
        self.assertEqual(check_price(
            "SOMECOIN", 20.0, reference_price=10.0)["reason"],
            "outside_tolerance")


class FailClosedTest(unittest.TestCase):
    def test_missing_price_fails_closed(self):
        for asset in ("USDC", "ETH", "SOMECOIN"):
            rej = check_price(asset, None,
                              reference_price=3000.0)
            self.assertEqual(rej["reason"],
                             "missing_or_unparseable_price", asset)
            self.assertIsNone(rej["rejected_price_usd"])

    def test_unparseable_and_bool_prices_fail_closed(self):
        for bad in ("", "not-a-price", object(), True, False):
            rej = check_price("USDC", bad)
            self.assertEqual(rej["reason"],
                             "missing_or_unparseable_price", repr(bad))

    def test_zero_and_negative_fail_closed(self):
        self.assertEqual(check_price("USDC", 0)["reason"],
                         "non_positive_price")
        self.assertEqual(check_price("USDC", -1.0)["reason"],
                         "non_positive_price")
        self.assertEqual(check_price("SOMECOIN", 0)["reason"],
                         "non_positive_price")

    def test_nan_and_inf_fail_closed(self):
        for bad in (math.nan, math.inf, -math.inf):
            rej = check_price("USDC", bad)
            self.assertEqual(rej["reason"], "non_finite_price")
            self.assertIsNone(rej["rejected_price_usd"])


class UnknownAssetTest(unittest.TestCase):
    def test_unknown_asset_valid_price_passes_unverified(self):
        # Documented pass-through: not verified, just not known.
        self.assertIsNone(check_price("SOMECOIN", 42.0))
        self.assertTrue(is_sane("SOMECOIN", 42.0))

    def test_unknown_asset_still_fails_on_invalid_price(self):
        self.assertIsNotNone(check_price("SOMECOIN", None))
        self.assertIsNotNone(check_price("SOMECOIN", math.nan))


class AddressBandsTest(unittest.TestCase):
    # Placeholder keys only -- callers register their real addresses.
    BANDS = {"0xplaceholder-usdc": ("USDC", (0.90, 1.10))}

    def test_address_registration_bands_unknown_symbol(self):
        rej = check_price(None, 140.89,
                          address="0xplaceholder-usdc",
                          address_bands=self.BANDS)
        self.assertEqual(rej["reason"], "out_of_band")
        self.assertEqual(rej["symbol"], "USDC")
        self.assertIsNone(check_price(
            None, 1.0, address="0xplaceholder-usdc",
            address_bands=self.BANDS))

    def test_address_match_is_case_insensitive(self):
        rej = check_price(None, 5.0,
                          address="0xPLACEHOLDER-USDC",
                          address_bands=self.BANDS)
        self.assertEqual(rej["reason"], "out_of_band")

    def test_address_band_overrides_symbol_band(self):
        bands = {"0xplaceholder-eurc": ("EURC", (0.90, 1.10))}
        rej = check_price("EURC", 1.20,
                          address="0xplaceholder-eurc",
                          address_bands=bands)
        self.assertEqual(rej["reason"], "out_of_band")

    def test_unregistered_address_falls_back_to_symbol(self):
        self.assertIsNone(check_price(
            "USDC", 1.0, address="0xplaceholder-other",
            address_bands=self.BANDS))
        self.assertIsNotNone(check_price(
            "USDC", 140.89, address="0xplaceholder-other",
            address_bands=self.BANDS))

    def test_custom_symbol_bands(self):
        bands = {"MYSTABLE": (0.99, 1.01)}
        self.assertIsNone(check_price("MYSTABLE", 1.0,
                                      symbol_bands=bands))
        self.assertEqual(check_price("MYSTABLE", 1.05,
                                     symbol_bands=bands)["reason"],
                         "out_of_band")
        # Defaults replaced, not merged: USDC now unknown.
        self.assertIsNone(check_price("USDC", 140.89,
                                      symbol_bands=bands))


class FilterSanePairsTest(unittest.TestCase):
    PAIRS = [
        {"priceUsd": "140.89", "liquidity": {"usd": 900000}},
        {"priceUsd": "1.00022", "liquidity": {"usd": 50000}},
        {"priceUsd": "0.9998", "liquidity": {"usd": 10000}},
    ]

    def test_wrong_pair_dropped_sane_pairs_kept(self):
        kept, rej = filter_sane_pairs(self.PAIRS, "USDC")
        self.assertEqual([p["priceUsd"] for p in kept],
                         ["1.00022", "0.9998"])
        self.assertEqual(rej["rejected_price_usd"], 140.89)
        self.assertEqual(rej["reason"], "out_of_band")

    def test_all_rejected_reports_deepest(self):
        pairs = [
            {"priceUsd": "140.89", "liquidity": {"usd": 10}},
            {"priceUsd": "55.0", "liquidity": {"usd": 999}},
        ]
        kept, rej = filter_sane_pairs(pairs, "USDC")
        self.assertEqual(kept, [])
        self.assertEqual(rej["rejected_price_usd"], 55.0)

    def test_all_sane_no_rejection(self):
        kept, rej = filter_sane_pairs(self.PAIRS[1:], "USDC")
        self.assertEqual(len(kept), 2)
        self.assertIsNone(rej)

    def test_missing_price_pair_dropped(self):
        kept, rej = filter_sane_pairs([{"liquidity": {"usd": 1}}],
                                      "USDC")
        self.assertEqual(kept, [])
        self.assertEqual(rej["reason"],
                         "missing_or_unparseable_price")


class GuardErrorTest(unittest.TestCase):
    def test_sane_price_no_error(self):
        self.assertIsNone(guard_error("USDC", 1.00022))

    def test_asset_key_and_address_echo(self):
        err = guard_error(
            None, 140.89, asset_key="token",
            address="0xplaceholder-usdc",
            address_bands={"0xplaceholder-usdc": ("USDC",
                                                  (0.90, 1.10))})
        self.assertEqual(err["token"], "0xplaceholder-usdc")
        self.assertEqual(err["symbol"], "USDC")

    def test_is_sane(self):
        self.assertTrue(is_sane("USDC", 1.0))
        self.assertFalse(is_sane("USDC", 140.89))


if __name__ == "__main__":
    unittest.main()
