"""Investment theses checked against the market at fixed horizons.

A thesis is one file per instrument, ``theses/<SYMBOL>.md``. Its entry price
and benchmark price are fetched here, never taken from the model. Reviews run
at fixed calendar-month horizons after the opening date, use only closes on
or before the horizon date, and are appended once: a written row never
changes. Whether the invalidation condition fired is not decided here — the
numbers are laid out for the session or the pre-market brief to judge.
"""

from __future__ import annotations

import calendar
import logging
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable, Iterable, Optional

from src.memory.store import (
    MemoryRefused,
    MemoryStore,
    clean_body,
    find_sensitive,
    render_frontmatter,
    settings,
    turn_inputs,
    utc_now,
    write_atomic,
)
from src.product.resources.frontmatter import parse_frontmatter

logger = logging.getLogger(__name__)

#: (symbol, start, end) -> ([(bar date, close), ...] ascending, source name)
PriceFetcher = Callable[[str, date, date], tuple[list[tuple[date, float]], str]]

_REVIEW_HEADER = "## Reviews"
_REVIEW_COLUMNS = "| horizon | as of | return | benchmark | excess |\n|---|---|---|---|---|"
_REVIEW_ROW_RE = re.compile(r"^\| (\d+M) \|", re.MULTILINE)
_SECTION_RE = re.compile(r"^## (Reason|Invalidation)\s*\n(.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)


def canonical_symbol(symbol: str) -> str:
    """Normalize a symbol the way the identity ledger does.

    Args:
        symbol: User or model spelling.

    Returns:
        Canonical upper-case symbol.
    """
    from src.product.identity.normalize import _normalize_symbol

    return _normalize_symbol(symbol)


def fetch_closes(symbol: str, start: date, end: date) -> tuple[list[tuple[date, float]], str]:
    """Fetch daily closes through the shared market-data gateway.

    Args:
        symbol: Canonical symbol.
        start: First date, inclusive.
        end: Last date, inclusive.

    Returns:
        Ascending (date, close) pairs and the source that served them; empty when unavailable.
    """
    from src.market_data import fetch_market_data

    payload = fetch_market_data(
        codes=[symbol], start_date=start.isoformat(), end_date=end.isoformat(),
        as_frames=True, include_provenance=True,
    )
    frame = payload.get(symbol)
    if frame is None or getattr(frame, "empty", True) or "close" not in frame:
        return [], ""
    provenance = (payload.get("_provenance") or {}).get(symbol) or {}
    closes = [
        (stamp.date(), float(value))
        for stamp, value in frame["close"].dropna().items()
        if stamp.date() <= end
    ]
    return closes, str(provenance.get("source", ""))


def add_months(day: date, months: int) -> date:
    """Add calendar months, clamping to the month's last day.

    Args:
        day: Start date.
        months: Months to add.

    Returns:
        The shifted date.
    """
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _float(value: object) -> Optional[float]:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Thesis:
    """One thesis file as read from disk."""

    path: Path
    symbol: str
    opened_at: date
    entry_price: Optional[float]
    entry_as_of: str
    entry_source: str
    benchmark: str
    benchmark_price: Optional[float]
    status: str
    source: str
    reason: str
    invalidation: str
    reviews: tuple[str, ...]
    auto_review: bool = False

    @property
    def user_owned(self) -> bool:
        """Whether the user wrote or edited this thesis.

        Returns:
            True unless the thesis says ``source: agent``.
        """
        return self.source != "agent"

    def reviewed(self) -> set[str]:
        """Horizon labels already written.

        Returns:
            Labels such as ``{"1M"}``.
        """
        return {row.split("|")[1].strip() for row in self.reviews}

    def due(self, today: date) -> list[int]:
        """Horizons (months) whose date has passed and that have no row yet.

        Args:
            today: The date to compare against.

        Returns:
            Due horizons in ascending order.
        """
        done = self.reviewed()
        return [
            months for months in settings()["review_horizon_months"]
            if f"{months}M" not in done and add_months(self.opened_at, months) <= today
        ]

    def index_line(self) -> str:
        """One line for ``MEMORY.md``.

        Returns:
            The index line.
        """
        last = self.reviews[-1] if self.reviews else "no review yet"
        return (
            f"- {self.symbol} — opened {self.opened_at.isoformat()} at {self.entry_price} "
            f"({self.entry_as_of}) · {self.status} · {self.source} · last: {last}"
        )

    def recall_text(self, today: date, rows: int) -> str:
        """Text shown when the instrument is mentioned.

        Args:
            today: Used to list horizons that are due but not yet computed.
            rows: How many recent review rows to include.

        Returns:
            Multi-line summary.
        """
        due = ", ".join(f"{m}M" for m in self.due(today))
        lines = [
            f"- [thesis {self.symbol} · opened {self.opened_at.isoformat()} at {self.entry_price} "
            f"as of {self.entry_as_of} vs {self.benchmark or 'no benchmark'} · {self.status} · by {self.source}]",
            f"  reason: {self.reason[:400]}",
            f"  invalidation: {self.invalidation[:300]}",
        ]
        lines += [f"  review {row}" for row in self.reviews[-rows:]]
        if due and self.status == "open":
            lines.append(f"  due reviews not yet computed: {due} (remember action=review)")
        return "\n".join(lines)


def _read(path: Path) -> Optional[Thesis]:
    try:
        meta, body = parse_frontmatter(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    try:
        opened = date.fromisoformat(str(meta.get("opened_at", ""))[:10])
    except ValueError:
        return None
    sections = {m.group(1): m.group(2).strip() for m in _SECTION_RE.finditer(body)}
    reviews = tuple(line.strip() for line in body.splitlines() if _REVIEW_ROW_RE.match(line.strip()))
    return Thesis(
        path=path,
        symbol=str(meta.get("symbol") or path.stem),
        opened_at=opened,
        entry_price=_float(meta.get("entry_price")),
        entry_as_of=str(meta.get("entry_as_of", "")),
        entry_source=str(meta.get("entry_source", "")),
        benchmark=str(meta.get("benchmark", "") or ""),
        benchmark_price=_float(meta.get("benchmark_price")),
        status=str(meta.get("status", "open")),
        source="agent" if meta.get("source") == "agent" else "user",
        reason=sections.get("Reason", ""),
        invalidation=sections.get("Invalidation", ""),
        reviews=reviews,
        auto_review=meta.get("auto_review") is True,
    )


def list_theses(store: MemoryStore) -> list[Thesis]:
    """Return every readable thesis, sorted by symbol.

    Args:
        store: Memory store.

    Returns:
        Theses on disk.
    """
    return [t for t in map(_read, sorted(store.theses_dir.glob("*.md"))) if t is not None]


def get_thesis(store: MemoryStore, symbol: str) -> Optional[Thesis]:
    """Return the thesis for ``symbol``, or None.

    Args:
        store: Memory store.
        symbol: Any spelling of the instrument.

    Returns:
        The thesis, if one exists; a bare ticker finds its one suffixed listing
        (``AAPL`` finds ``AAPL.US``).
    """
    canonical = canonical_symbol(symbol)
    path = store.theses_dir / f"{canonical}.md"
    if path.exists():
        return _read(path)
    listed = [t for t in list_theses(store) if t.symbol.rsplit(".", 1)[0] == canonical]
    return listed[0] if len(listed) == 1 else None


def _body(reason: str, invalidation: str, reviews: Iterable[str]) -> str:
    rows = list(reviews)
    parts = [f"## Reason\n\n{reason}", f"## Invalidation\n\n{invalidation}", f"{_REVIEW_HEADER}\n\n{_REVIEW_COLUMNS}"]
    return "\n\n".join(parts) + ("\n" + "\n".join(rows) if rows else "")


def _last_close(closes: list[tuple[date, float]], on_or_before: date) -> Optional[tuple[date, float]]:
    eligible = [pair for pair in closes if pair[0] <= on_or_before]
    return eligible[-1] if eligible else None


def save_thesis(
    store: MemoryStore,
    symbol: str,
    reason: str,
    invalidation: str,
    *,
    status: Optional[str] = None,
    source: str = "agent",
    session_id: str = "",
    fetch: Optional[PriceFetcher] = None,
) -> Thesis:
    """Open a thesis, or update the reason, invalidation or status of an existing one.

    Args:
        store: Memory store.
        symbol: Instrument.
        reason: Why the position or view is held.
        invalidation: What would prove it wrong.
        status: ``open`` or ``closed``; omitted keeps the current status.
        source: ``agent`` or ``user``.
        session_id: Session that wrote it.
        fetch: Price source; defaults to :func:`fetch_closes`.

    Returns:
        The saved thesis.

    Raises:
        ValueError: If arguments are missing or the entry price cannot be fetched.
        MemoryRefused: If the text holds a secret or an agent write targets a user thesis.
    """
    fetch = fetch or fetch_closes
    canonical = canonical_symbol(symbol)
    if not canonical or not reason.strip() or not invalidation.strip():
        raise ValueError("symbol, reason and invalidation are required")
    if status not in (None, "open", "closed"):
        raise ValueError("status must be open or closed")
    if find_sensitive(f"{reason}\n{invalidation}"):
        raise MemoryRefused("refused: the text looks like a secret; secrets are never stored in memory")
    path = store.theses_dir / f"{canonical}.md"
    current = _read(path) if path.exists() else None
    if current and current.user_owned and source == "agent":
        raise MemoryRefused(
            f"the {canonical} thesis was written by the user; ask them to change it "
            f"(vibe-trading memory edit {canonical})"
        )
    if current:
        meta, _ = parse_frontmatter(path.read_text(encoding="utf-8"))
        meta["status"] = status or current.status
        meta["updated_at"] = utc_now().strftime("%Y-%m-%dT%H:%M:%SZ")
        reviews = current.reviews
    else:
        from backtest.benchmark import default_benchmark

        today = utc_now().date()
        closes, price_source = fetch(canonical, add_months(today, -1), today)
        entry = _last_close(closes, today)
        if entry is None:
            raise ValueError(f"no recent close for {canonical}; a thesis needs an observed entry price")
        benchmark = default_benchmark([canonical], "auto") or ""
        bench_entry = None
        if benchmark:
            bench_closes, _ = fetch(benchmark, add_months(today, -1), entry[0])
            bench_entry = _last_close(bench_closes, entry[0])
        meta = {
            "symbol": canonical,
            "auto_review": True,
            "opened_at": entry[0].isoformat(),
            "entry_price": round(entry[1], 6),
            "entry_as_of": entry[0].isoformat(),
            "entry_source": price_source or None,
            "benchmark": benchmark or None,
            "benchmark_price": round(bench_entry[1], 6) if bench_entry else None,
            "status": status or "open",
            "source": source,
            "session_id": session_id or None,
            "inputs": list(turn_inputs.get()) or None,
            "updated_at": utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        reviews = ()
    write_atomic(path, render_frontmatter(meta, _body(clean_body(reason), clean_body(invalidation), reviews)))
    store.rebuild_index()
    saved = _read(path)
    assert saved is not None
    return saved


def _pct(value: Optional[float]) -> str:
    return "n/a" if value is None else f"{value * 100:+.2f}%"


def review_theses(
    store: MemoryStore,
    symbol: Optional[str] = None,
    *,
    today: Optional[date] = None,
    fetch: Optional[PriceFetcher] = None,
) -> list[str]:
    """Append every due review row.

    Args:
        store: Memory store.
        symbol: Limit to one instrument; None reviews every open thesis.
        today: Reference date (defaults to today, UTC).
        fetch: Price source; defaults to :func:`fetch_closes`.

    Returns:
        ``"<SYMBOL> <row>"`` for each row written.
    """
    fetch = fetch or fetch_closes
    today = today or utc_now().date()
    targets = [get_thesis(store, symbol)] if symbol else list_theses(store)
    written: list[str] = []
    for thesis in [t for t in targets if t is not None and t.status == "open" and t.entry_price]:
        due = thesis.due(today)
        if not due:
            continue
        last_day = add_months(thesis.opened_at, max(due))
        closes, _ = fetch(thesis.symbol, thesis.opened_at, last_day)
        bench, _ = fetch(thesis.benchmark, thesis.opened_at, last_day) if thesis.benchmark else ([], "")
        rows = []
        for months in due:
            horizon = add_months(thesis.opened_at, months)
            close = _last_close(closes, horizon)
            if close is None or close[0] <= thesis.opened_at:
                continue
            ret = close[1] / thesis.entry_price - 1
            bench_close = _last_close(bench, horizon)
            bench_ret = (
                bench_close[1] / thesis.benchmark_price - 1
                if bench_close and thesis.benchmark_price else None
            )
            excess = None if bench_ret is None else ret - bench_ret
            rows.append(
                f"| {months}M | {close[0].isoformat()} | {_pct(ret)} | "
                f"{thesis.benchmark or 'n/a'} {_pct(bench_ret)} | {_pct(excess)} |"
            )
        if not rows:
            continue
        # Revalidate after network I/O. Concurrent manual and scheduled reviews
        # may fetch the same horizon, but only one can publish it.
        import sqlite3
        from contextlib import closing

        with closing(sqlite3.connect(store.root / ".reviews.lock")) as lock:
            lock.execute("BEGIN IMMEDIATE")
            current = _read(thesis.path)
            if not current or current.status != "open" or current.opened_at != thesis.opened_at:
                continue
            rows = [row for row in rows if row.split("|")[1].strip() not in current.reviewed()]
            if not rows:
                continue
            original = thesis.path.read_text(encoding="utf-8")
            write_atomic(thesis.path, original.rstrip() + "\n" + "\n".join(rows) + "\n")
        written += [f"{thesis.symbol} {row}" for row in rows]
    if written:
        store.rebuild_index()
    return written


def scheduled_review() -> None:
    """Entry point of the ``system:thesis-review`` job: review every open thesis."""
    rows = review_theses(MemoryStore())
    logger.info("thesis review wrote %d row(s)", len(rows))
