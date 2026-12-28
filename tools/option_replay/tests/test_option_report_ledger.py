"""Run separately under the existing isolated QA-02 PostgreSQL prerequisites."""

import json

from tests.acceptance.simulator.markets.conftest import active, isolated  # noqa: F401
from tests.acceptance.simulator.markets.observer import profile, sample
from tools.option_replay import __main__ as cli


def test_report_leaves_funded_trading_ledger_unchanged(active, tmp_path, capsys):
    before = sample(*active)
    assert before["positions"] == {"US-S": 4, "HK-S": 100, "US-C": 0, "US-P": 0, "HK-C": 0, "HK-P": 0}
    trace = tmp_path / "calls"
    with profile(trace):
        assert cli.main(["--json"]) == 0
    after = sample(*active)
    data = json.loads(capsys.readouterr().out)
    assert [len(c["events"]) for c in data["contracts"]] == [4, 9, 4, 9]
    # Includes the non-transactional write counter, not just the end balances.
    assert after == before
    calls = [json.loads(line)[-1] for line in trace.read_bytes().splitlines()]
    assert len(calls) >= 2 and all(name.endswith(".marker") for name in calls)
