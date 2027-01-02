# Hang Seng Index factor benchmark

The `hsi` universe uses the [official Hang Seng Indexes November 20, 2026 review, Appendix 1](https://www.hsi.com.hk/content/dam/wpb/hsil/en_hk/press_releases/content/20261120T174500.pdf).
The appendix confirms 95 members effective December 7, 2026. The benchmark
reports the source and effective date. It applies that dated roster across the
requested price window, which makes historical results survivorship-biased.
Each reviewed roster version uses a separate price panel cache.

The official appendix supplies all benchmark members. A roster audit requires
an exact normalized symbol-set match with the official snapshot. A same-count
swap fails that comparison. Wikipedia is used only for the audit. To refresh
the benchmark membership, verify a new official review, then update the
documented roster and cache version together.

The existing public market-data loaders supply HKD daily bars. The panel
preserves observed dates and missing prices. It reports requested, usable and
missing instruments and provider provenance. At least two instruments need
observed closes. Appendix 1 reporting groups are used for sector fields. OHLC4
is an approximation for VWAP. Prices retain the provider's adjustment basis.

## Real-data smoke on December 18, 2026 (Pacific time)

Tested using upstream base `83294cae` and this HSI change. The benchmark's
panel loader fetched **95 of 95 histories** for December 7–17 inclusive.
Tencent returned nine observed daily dates, for 855 nonmissing closes.
Its records reported raw prices and volume in shares. This checks the
constituents and price panel on the stated window.

[Wikipedia revision 1377881667](https://en.wikipedia.org/w/index.php?title=Hang_Seng_Index&oldid=1377881667)
returned 85 names. Of those, 84 matched the official appendix, 11 official names
were absent, and `0881.HK` was extra. The Wikipedia roster is ineligible.
The usable 95-name price result came from the explicit official roster.

Reproduce the price coverage check from the repository root:

```bash
PYTHONPATH=agent python - <<'PY'
from src.factors.universes.hsi import load_panel

panel = load_panel("2026-12-07", "2026-12-17")
meta = panel["_meta"]
print(meta["fetched_instruments"], "of", meta["requested_instruments"])
print(meta["price_sources"], meta["missing_instruments"])
print("Observed closes:", int(panel["close"].notna().sum().sum()))
PY
```
