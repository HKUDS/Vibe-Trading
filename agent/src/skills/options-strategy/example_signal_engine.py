"""Copy to code/signal_engine.py and select a strategy in signal_parameters."""

from backtest.engines.option_strategies import ENGINES


class SignalEngine:
    """Run one of the bundled option strategies, defaulting to an iron condor."""

    def __init__(self, strategy="iron_condor", **parameters):
        if strategy not in ENGINES:
            raise ValueError(f"Unknown option strategy {strategy!r}. Choose from {sorted(ENGINES)}")
        self.book = ENGINES[strategy](**parameters)

    def generate(self, data_map):
        """Generate instructions using only completed bars.

        Args:
            data_map: Underlying prices through the decision cutoff.

        Returns:
            Dated open and close instructions with option legs.
        """
        return self.book.generate(data_map)
