"""Simulated event receipts and dated mappings for the unchanged three venue inputs."""

from pathlib import Path

from ..venue_adapters import PROFILES

DIR = Path(__file__).resolve().parent


def samples(case, *, trades=None):
    if case not in ("index", "cutoff", "identity", "gaps"):
        raise ValueError("unknown sample")
    inputs = {
        venue: dict(
            trades=trades[venue] if trades is not None else (DIR / "venue_fees" / f"{venue}.csv").read_bytes(),
            events=(DIR / "venue_scope" / f"{venue}.events.csv").read_bytes(),
            assets=(DIR / "venue_scope" / f"{venue}.assets.csv").read_bytes(),
        )
        for venue in PROFILES
    }
    if case == "identity":
        inputs["harbor"]["trades"] += """
T3,demo,2026/01/08 00:30:00,买入,AAA.US,1,80,80,USD,0.02,0.01
T4,demo,2026/01/08 00:40:00,买入,AAA,2,35,70,USD,0.02,0.01
""".lstrip().encode()
        inputs["orbit"]["trades"] += b"""demo,T4,2026-01-07T17:00:00Z,XCO/EUR,BUY,0.2,35,7,EUR,-0.03,EUR
demo,T5,2026-01-07T17:10:00Z,AAA/USD,BUY,0.1,10,1,USD,-0.01,USD
"""
        for venue, ident, stamp in (
            ("harbor", "T3", "16:30"),
            ("harbor", "T4", "16:40"),
            ("orbit", "T4", "17:00"),
            ("orbit", "T5", "17:10"),
        ):
            inputs[venue]["events"] += f"""demo,{ident},trade,2026-01-07T{stamp}:00Z,2026-01-07T{stamp}:01Z
demo,{ident},settlement,2026-01-08T10:00:00Z,2026-01-08T10:05:00Z
""".encode()
    if case == "gaps":
        north = inputs["north"]
        north["events"] = (
            north["events"]
            .replace(b"01-06T14:00", b"01-05T14:00")
            .replace(b"01-06T15:00:00Z\n", b"01-06T14:59:59Z\n")
        )
        inputs["harbor"]["assets"] = inputs["harbor"]["assets"].replace(b"2027-01-01", b"2026-01-06", 1)
        inputs["harbor"][
            "assets"
        ] += b"harbor,BBB,equity,EQ-999,USD,2026-01-01T00:00:00Z,2026-01-06T00:00:00Z,2026-01-01T00:00:00Z\n"
        inputs["orbit"]["assets"] = inputs["orbit"]["assets"].replace(b"TOKEN-91,USD", b"TOKEN-91,EUR")
    return inputs
