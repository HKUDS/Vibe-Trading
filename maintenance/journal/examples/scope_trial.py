"""Offline fixtures use a fixed access clock, independent of the reporting cutoff."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from ..strategy_card import encode
from ..venue_access import READ, provision, revoke
from ..venue_scope import _snapshot
from ..scope_receipt import render
from .scope_samples import samples

CASES = dict(index="完整核对", access="只读授权", cutoff="提前截止", identity="资产对照", gaps="证据异常")
START = "2026-02-01T00:00:00Z"
ACCESS = "2026-02-03T12:00:00Z"
END = "2026-02-04T00:00:00Z"
CUTOFF = "2026-01-06T16:30:00Z"


def _demo(desk, case, *, trades=None):
    files = samples("index" if case == "access" else case, trades=trades)
    if case == "access":
        files = {"north": files["north"]}
    provision(desk, files, starts=START, expires=END)
    token = (desk / "reader.key").read_bytes()
    request = dict(
        at=ACCESS,
        venues=list(files),
        account="demo",
        month="2026-01",
        action=READ,
        as_of=CUTOFF if case == "cutoff" else START,
    )
    report = _snapshot(desk, token, **request)
    if case == "access":
        denied = []
        for label, overrides in (
            ("写入订单", dict(action="place_order")),
            ("发起转账", dict(action="transfer")),
            ("超出平台范围", dict(venues=["north", "orbit"])),
            ("其他账户", dict(account="outside")),
            ("其他期间", dict(month="2025-12")),
            ("凭据不匹配", {}),
            ("早于生效时间", dict(at="2026-01-31T23:59:59Z")),
            ("到期边界", dict(at=END)),
            ("撤销后读取", {}),
        ):
            if label == "撤销后读取":
                revoke(desk)
            try:
                _snapshot(desk, b"invalid" if label == "凭据不匹配" else token, **(request | overrides))
            except PermissionError as error:
                denied.append(dict(test=label, reason=str(error)))
            else:
                raise AssertionError("unexpected authorization")
        report["denied_tests"] = denied
    return report


def trial(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    with TemporaryDirectory() as tmp:
        for case in CASES:
            report = _demo(Path(tmp) / case, case)
            (root / f"{case}.json").write_bytes(encode(report) + b"\n")
            (root / f"{case}.html").write_bytes(render(report, case, CASES))
            print(case, report["counts"], len(report.get("denied_tests", [])))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    trial(parser.parse_args().directory)
