"""Composite signal engine over Alpha Zoo factors.

Ingests one or more alphas from the Alpha Zoo registry and combines them into
a single signal panel. Unlike ``example_signal_engine`` (per-symbol API that
takes ``dict[code, OHLCV DataFrame]`` and returns ``dict[code, Series]``), this
engine consumes a wide-panel ``dict[str, pd.DataFrame]`` -- the same shape the
registry's ``Alpha.compute(panel)`` contract uses -- and produces a panel
signal of the same shape as ``panel["close"]``.

Pipeline (executed by ``compute_signal``):

1. For each ``alpha_id`` in ``alpha_ids``, call ``Registry.compute(alpha_id, panel)``.
   Unknown, unavailable or broken factors fail the strategy.
2. Optionally cross-sectionally z-score each alpha panel per date.
3. Weighted sum across selected factors (equal weights when ``weights is None``).
4. If ``top_n`` and/or ``bottom_n`` are set, convert the composite to
   discrete positions in ``{-1.0, 0.0, +1.0}`` (long top-N, short bottom-N,
   long-short when both are set). Otherwise return the raw composite score
   and let the caller decide how to size positions.

NaN policy: NaN is preserved wherever any alpha is NaN for that cell, or
when the row had no valid cross-sectional data to standardize. We never
silently fill with zero.

Module loading: the multi-factor skill directory contains a hyphen, so this
file is not import-friendly via ``import agent.src.skills.multi-factor``.
``Registry`` is imported lazily inside ``compute_signal`` so the module
loads even when ``src.factors`` is not on ``sys.path`` (callers that only
want the dataclass shape can still import it for inspection/testing).
"""

from dataclasses import dataclass, field
from typing import Any, Optional, Tuple

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class ZooSignalEngine:
    """Composite signal engine over Alpha Zoo factors.

    Attributes:
        alpha_ids: Ordered tuple of alpha IDs to combine.
        weights: Optional per-alpha weights; defaults to equal weights. Must
            match ``len(alpha_ids)`` when given. Weights are normalized by absolute sum.
        standardize: If True, cross-sectionally z-score each alpha per date
            before combining. Recommended whenever alphas have heterogeneous
            scales.
        top_n: If set, the top-N names by composite score on each date take
            ``+1.0`` and everyone else takes ``0.0`` (long-only). Must be
            positive.
        bottom_n: Symmetric short side -- bottom-N names take ``-1.0``. Can
            coexist with ``top_n`` for long-short signals. Must be positive.
    """

    alpha_ids: Tuple[str, ...]
    weights: Optional[Tuple[float, ...]] = None
    standardize: bool = True
    top_n: Optional[int] = None
    bottom_n: Optional[int] = None
    # Optional injected registry (chiefly for tests); when ``None`` we lazily
    # construct ``Registry()`` on first compute_signal call. Typed as ``Any``
    # to avoid dataclass forward-ref resolution at class-creation time when
    # the module is loaded via ``importlib.util.spec_from_file_location``.
    _registry: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.alpha_ids, tuple):
            # Allow list at construction site for ergonomic from_zoo; freeze here.
            object.__setattr__(self, "alpha_ids", tuple(self.alpha_ids))
        if len(self.alpha_ids) == 0:
            raise ValueError("alpha_ids must contain at least one alpha_id")
        if self.weights is not None:
            weights = tuple(self.weights)
            if len(weights) != len(self.alpha_ids):
                raise ValueError(
                    f"weights length {len(weights)} != alpha_ids length {len(self.alpha_ids)}"
                )
            object.__setattr__(self, "weights", weights)
        if self.top_n is not None and self.top_n <= 0:
            raise ValueError(f"top_n must be positive, got {self.top_n}")
        if self.bottom_n is not None and self.bottom_n <= 0:
            raise ValueError(f"bottom_n must be positive, got {self.bottom_n}")

    # ── Constructors ──

    @classmethod
    def from_zoo(
        cls,
        alpha_ids,
        weights=None,
        *,
        standardize: bool = True,
        top_n: Optional[int] = None,
        bottom_n: Optional[int] = None,
        registry: Any = None,
    ) -> "ZooSignalEngine":
        """Build an engine that pulls alphas from the (bundled) Alpha Zoo.

        Args:
            alpha_ids: Alpha IDs to combine, e.g. ``["alpha101_001", "gtja191_002"]``.
            weights: Optional per-alpha weights; defaults to equal weights.
            standardize: Cross-sectionally z-score each alpha per date.
            top_n: Long top-N names (positive integer).
            bottom_n: Short bottom-N names (positive integer).
            registry: Pre-built ``Registry`` (chiefly for tests / alternative
                zoo roots). When ``None``, a default ``Registry()`` is built
                lazily on first ``compute_signal`` call.

        Returns:
            An immutable ``ZooSignalEngine`` instance.
        """
        return cls(
            alpha_ids=tuple(alpha_ids),
            weights=tuple(weights) if weights is not None else None,
            standardize=standardize,
            top_n=top_n,
            bottom_n=bottom_n,
            _registry=registry,
        )

    # ── Core compute ──

    def compute_signal(self, panel: dict[str, pd.DataFrame]) -> pd.DataFrame:
        """Compose the requested alphas into a single signal panel.

        Args:
            panel: Wide panel dict with at minimum ``panel["close"]`` -- index
                is the date axis, columns are instrument codes. Other keys
                (``open``/``high``/``low``/``volume``/``vwap``/``amount``/...)
                are forwarded to each alpha's ``compute(panel)``.

        Returns:
            DataFrame of the same shape as ``panel["close"]``. When ``top_n``
            and/or ``bottom_n`` are set, values are in ``{-1.0, 0.0, +1.0}``
            (NaN positions become 0). Otherwise the raw composite score is
            returned with NaN preserved.

        Raises:
            ValueError: ``panel`` lacks the ``close`` reference frame.
        """
        ref = panel.get("close")
        if ref is None:
            raise ValueError("panel must contain a 'close' DataFrame to anchor output shape")

        registry = self._registry if self._registry is not None else _default_registry()

        from src.quantlib.combination import combine_factors

        if len(set(self.alpha_ids)) != len(self.alpha_ids):
            raise ValueError("Select distinct factor identifiers")
        raw = {aid: registry.compute(aid, panel) for aid in self.alpha_ids}
        weights = dict(zip(self.alpha_ids, self.weights, strict=True)) if self.weights is not None else None
        result = combine_factors(
            raw, method="explicit" if weights else "equal", weights=weights, standardize=self.standardize
        )
        composite = result.composite.reindex_like(ref)
        for values in raw.values():
            composite = composite.where(np.isfinite(values))
            if self.standardize:
                composite = composite.where(values.std(axis=1).gt(1e-12), axis=0)

        if self.top_n is None and self.bottom_n is None:
            return composite

        return self._to_positions(composite)

    def _to_positions(self, composite: pd.DataFrame) -> pd.DataFrame:
        """Convert continuous composite scores to ``{-1, 0, +1}`` positions.

        Args:
            composite: Per-date composite score panel.

        Returns:
            Position panel with the same shape, NaN treated as 0 (no position).
        """
        positions = pd.DataFrame(0.0, index=composite.index, columns=composite.columns)
        ranks_desc = composite.rank(axis=1, method="first", ascending=False, na_option="bottom")
        ranks_asc = composite.rank(axis=1, method="first", ascending=True, na_option="bottom")
        # Rows that have zero valid names take no positions at all.
        valid_row = composite.notna().any(axis=1)

        if self.top_n is not None:
            top_mask = ranks_desc.le(self.top_n) & composite.notna()
            top_mask = top_mask.mul(valid_row, axis=0).astype(bool)
            positions = positions.mask(top_mask, 1.0)

        if self.bottom_n is not None:
            bot_mask = ranks_asc.le(self.bottom_n) & composite.notna()
            bot_mask = bot_mask.mul(valid_row, axis=0).astype(bool)
            # If a name is both top and bottom (degenerate -- only happens
            # when top_n + bottom_n > valid_count), prefer the long side.
            bot_mask = bot_mask & ~positions.gt(0)
            positions = positions.mask(bot_mask, -1.0)

        return positions

    # ── Adapter for current engines ──

    def generate(self, data_map: dict[str, pd.DataFrame]) -> dict[str, pd.Series]:
        """Adapter so the engine plugs into existing ``run_backtest`` pipelines.

        The bundled backtest engines expect ``signal_engine.generate(data_map)``
        returning ``dict[code, Series]``. This method assembles the wide
        panel from ``data_map``, calls ``compute_signal``, and returns the
        per-symbol slices. When ``top_n``/``bottom_n`` is unset, the raw
        composite score is clipped to ``[-1, 1]`` to match the engine's
        weight-normalization contract.

        Args:
            data_map: ``code -> OHLCV DataFrame`` with at least the columns
                ``open``, ``high``, ``low``, ``close``, ``volume``.

        Returns:
            ``code -> signal Series`` aligned to each input's index.
        """
        if not data_map:
            return {}
        codes = list(data_map.keys())
        all_dates = sorted(set().union(*(df.index for df in data_map.values())))
        date_index = pd.DatetimeIndex(all_dates)

        panel: dict[str, pd.DataFrame] = {}
        for col in ("open", "high", "low", "close", "volume", "vwap", "amount"):
            frames: dict[str, pd.Series] = {}
            for code in codes:
                df = data_map[code]
                if col in df.columns:
                    frames[code] = df[col]
            if not frames:
                continue
            panel[col] = pd.DataFrame(frames).reindex(date_index)

        if "close" not in panel:
            raise ValueError("data_map entries must contain a 'close' column")

        composite = self.compute_signal(panel)
        if self.top_n is None and self.bottom_n is None:
            # Clip raw composite to engine's [-1, 1] weight space.
            composite = composite.clip(-1.0, 1.0)

        out: dict[str, pd.Series] = {}
        for code in codes:
            if code in composite.columns:
                series = composite[code].reindex(data_map[code].index).fillna(0.0)
            else:
                series = pd.Series(0.0, index=data_map[code].index)
            out[code] = series
        return out


def _default_registry():
    """Use the process-wide bundled registry without importing it at module load."""
    from src.factors.registry import get_default_registry

    return get_default_registry()
