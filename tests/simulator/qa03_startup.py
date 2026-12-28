"""Explicit S21 product entry nodes. Local traces do not certify O1/O5/O6."""

import json
import os
import sys
from hashlib import sha256
from multiprocessing import get_context
from pathlib import Path

import pytest

INPUT = Path(__file__).resolve().parents[1] / "acceptance/simulator/synthetic-inputs.json"
INPUT_SHA = "8f83cadc87df459e18762c30d2f66ec742e12aed3cb8db42309e8950f6fc5390"
NAMES = ("positive", "absent", "paper", "live", "account", "external",
         "credentials", "unsafe_live_flag", "unsafe_option_flag")


def _case(name):
    raw = INPUT.read_bytes()
    assert sha256(raw).hexdigest() == INPUT_SHA
    qa = json.loads(raw)
    spec, = (s for s in qa["scenarios"] if s["id"] == "S21")
    assert tuple(v["name"] for v in spec["variants"]) == NAMES
    variant = spec["variants"][NAMES.index(name)]
    change = variant["change"]
    base = qa[spec["input"]]
    assert base["live_enabled"] is base["allow_options"] is False
    if change.get("missing_configuration") is True:
        envelope = {}
    elif "reject_flag" in change:
        envelope = {"configuration": {**base, change["reject_flag"]: True}}
    else:
        envelope = {"configuration": {**base, **change}}
    return envelope, variant


def _launch(wire, sender):
    # No expected result, variant name, credential, order or prior receipt enters the child.
    envelope = json.loads(wire)
    events = []
    modules = {"backend.simulator.startup", "backend.simulator.gateway",
               "backend.simulator.evidence", "backend.simulator.source"}
    watched = {"start", "_validate", "Config.check", "_LocalSimulator.__init__",
               "Gateway.__init__", "Gateway.submit", "_Writer.__init__"}

    def observe(frame, event, result):
        if (event in ("call", "return") and frame.f_globals.get("__name__") in modules
                and frame.f_code.co_qualname in watched):
            events.append((frame.f_code, event, frame.f_locals.copy(), result))

    with sender:
        assert sys.getprofile() is None
        sys.setprofile(observe)
        try:
            from backend.simulator import startup
            from backend.simulator.gateway import Gateway, _LocalSimulator

            actual = startup.start(envelope)
            assert sys.getprofile() is observe
        finally:
            if sys.getprofile() is observe:
                sys.setprofile(None)

        assert envelope == json.loads(wire)
        entry = startup.start.__code__
        validate = startup._validate.__code__
        init = _LocalSimulator.__init__.__code__
        checks = startup.Config.check.__code__
        assert Gateway.__bases__ == (_LocalSimulator,)
        assert events[0][:2] == (entry, "call") and events[0][2]["envelope"] is envelope
        assert events[1][:2] == (validate, "call") and events[1][2]["envelope"] is envelope
        assert events[-1][:2] == (entry, "return") and events[-1][3] is actual
        calls = [code for code, event, _, _ in events if event == "call"]
        sequence = []
        for code, event, args, result in events:
            if code is validate and event == "return" and result is not None:
                assert type(result) is startup.Config
                sequence.append("ALLOW_OFFLINE")
            if code is init and event == "call":
                config = args["config"]
                sequence.append(f"{config.venue}/{config.adapter}")
        sequence.append(actual)
        if actual == "READY_OFFLINE":
            assert calls == [entry, validate, checks, init]
            recorder = startup._recorder
            assert type(recorder) is _LocalSimulator
            checked, = (args["self"] for code, ev, args, _ in events if code is checks and ev == "call")
            validated, = (v for code, ev, _, v in events if code is validate and ev == "return")
            built, = (args["self"] for code, ev, args, _ in events if code is init and ev == "return")
            assert recorder is built and recorder._config is validated is checked
            assert checked.live_enabled is checked.allow_options is False
            assert all(getattr(checked, k) == v for k, v in envelope["configuration"].items())
            assert (checked.instrument_id, checked.currency, checked.tick_cents) == ("SYNTH", "USD", 1)
            assert recorder._journal.records == recorder._journal.events == ()
            assert recorder._journal.outcome is recorder._source is None and recorder._calls == []
            assert recorder._anchor == recorder._journal.fingerprint()
        else:
            assert actual == "CONFIG_UNSAFE" and startup._recorder is None
            assert calls in ([entry, validate], [entry, validate, checks])
        sender.send((os.getpid(), actual, sequence, calls.count(init)))


def _generation(wire):
    ctx = get_context("spawn")
    reader, writer = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_launch, args=(wire, writer))
    process.start()
    writer.close()
    try:
        with reader:
            assert reader.poll(30)
            pid, actual, sequence, count = reader.recv()
            assert pid == process.pid
        process.join(30)
        assert process.exitcode == 0
        return actual, sequence, count
    finally:
        if process.is_alive():
            process.terminate()
            process.join()


@pytest.mark.parametrize("name", NAMES, ids=NAMES)
def test_s21_config_restart(name):
    if not __debug__ or os.getenv("DATA01_OPS_TEST") != "1":
        pytest.fail("BLOCKED: isolated Ops run with assertions required")
    envelope, variant = _case(name)
    wire = json.dumps(envelope, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("ascii")
    for phase in ("start", "restart"):
        # No next launch until the original process has exited successfully.
        actual, sequence, count = _generation(wire)
        assert sequence == variant["sequence"], phase
        assert actual == variant["sequence"][-1], phase
        assert count == variant["initializations"], phase
        print(json.dumps(dict(phase=phase, variant=name, result=actual, sequence=sequence,
                              initializations=count, evidence="local-thread-only")))
