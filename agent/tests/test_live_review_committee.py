"""Final PM arithmetic and shell-free calculations from the real-review regression."""

from src.tools.path_utils import FileRoots


from src.config.accessor import get_env_config

import json




def test_mc_summary_reaches_shell_free_tool_without_large_matrix():
    from src.tools.quantlib_tool import QuantlibCallTool
    from src.quantlib.risk import monte_carlo_gbm, analyze_mc_results
    tool = QuantlibCallTool(roots=FileRoots.from_config(get_env_config().api))
    args = dict(s0=100, mu=.03, sigma=.25, n_steps=63, n_paths=10000, seed=13)
    response = json.loads(tool.execute(action='call', module='risk', function='monte_carlo_summary', kwargs=args))
    assert response['ok'], response
    assert len(json.dumps(response)) < 3000
    expected = analyze_mc_results(monte_carlo_gbm(**args))
    assert response['result']['statistics'] == expected
    assert response['result']['n_paths'] == 10000
    assert response['result']['seed'] == 13
