"""Offline v1 metadata, deterministic synthetic grids and S17/S18 rejections."""

import json
import random
from copy import deepcopy
from dataclasses import asdict, replace
from decimal import Decimal, localcontext
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from backend.options.chain import Context, Rejected, build_chain, preview_option


ROOT = Path(__file__).resolve().parents[2]
V1 = ROOT / "contracts/v1"
SAMPLE = json.loads((ROOT / "fixtures/synthetic/options/chain.json").read_text())
QA = json.loads((ROOT / "tests/acceptance/simulator/synthetic-inputs.json").read_text())
S18 = next(case for case in QA["scenarios"] if case["id"] == "S18")
CONTEXT = Context(**SAMPLE["context"])
NOW = SAMPLE["as_of"]
QUOTE = SAMPLE["quote"]
STANDARD, ADJUSTED = SAMPLE["templates"]
M = "OPTION_MULTIPLIER_INVALID"
D = "OPTION_DELIVERABLE_INVALID"
X = "SCHEMA_INVALID"
O = "OPTIONS_DISABLED"


def generate(**changes):
    return build_chain(**{**SAMPLE, "context": CONTEXT, **changes})


def preview(value):
    return preview_option(value, context=CONTEXT, as_of=NOW)


def test_reproducible_grid_and_v1_compatibility():
    assert STANDARD == json.loads((V1 / "examples/option-preview.json").read_text())
    assert QUOTE == json.loads((V1 / "examples/quote.json").read_text())
    schema = Draft202012Validator(json.loads((V1 / "option-preview.schema.json").read_text()),
                                  format_checker=FormatChecker())
    original = deepcopy(SAMPLE)
    state = random.getstate()
    rows = generate()
    assert rows == generate() == generate(templates=[ADJUSTED, STANDARD])
    assert random.getstate() == state
    assert SAMPLE == original
    assert [(r.instrument.expiry, r.instrument.strike) for r in rows] == [
        (expiry, strike) for expiry in ("2026-02-20", "2026-03-20")
        for strike in ("9.70", "10.00", "10.30")
    ]
    assert generate(seed=1)[0].instrument.strike == "9.80"
    assert generate(quote=dict(QUOTE, price="20.00"))[0].instrument.strike == "9.40"
    for row in rows:
        value = asdict(row.instrument)
        schema.validate(value)
        assert preview(value) == row
        assert asdict(row)["status"] == O


@pytest.mark.parametrize("template,usd,shares,relation", [
    (STANDARD, "100.00", 100, "EQUAL_COUNTS"),
    (dict(STANDARD, deliverable=ADJUSTED["deliverable"]), "100.00", 75, "DIFFERENT_COUNTS"),
    (ADJUSTED, "138.75", 225, "DIFFERENT_COUNTS"),
    (dict(ADJUSTED, multiplier="1"), "3.75", 225, "DIFFERENT_COUNTS"),
])
def test_independent_premium_and_delivery(template, usd, shares, relation):
    row = preview(template)
    assert (row.premium_total_usd, row.deliverable_shares, row.delivery_relation) == (
        usd, shares, relation)
    assert row.status == O


def test_maximum_quantities_are_exact_even_with_low_decimal_precision():
    value = dict(STANDARD, qty="999999999", multiplier="999999999", premium="999999999.99")
    with localcontext() as ctx:
        ctx.prec = 40
        expected = Decimal("999999999.99") * 999999999 ** 2
        ctx.prec = 6
        assert preview(value).premium_total_usd == str(expected)


@pytest.mark.parametrize("now,state", [
    ("2026-02-19T23:59:59.999Z", "BEFORE_EXPIRY_DATE"),
    ("2026-02-20T00:00:00.000Z", "EXPIRY_DATE"),
    ("2026-02-20T23:59:59.999Z", "EXPIRY_DATE"),
    ("2026-02-21T00:00:00.000Z", "AFTER_EXPIRY_DATE"),
])
def test_expiry_is_a_utc_date_only(now, state):
    row = preview_option(STANDARD, context=CONTEXT, as_of=now)
    assert (row.expiry_state, row.status) == (state, O)


@pytest.mark.parametrize("changes,reason", [
    ({"environment": "PAPER", "account_id": "B"}, "ENVIRONMENT_MISMATCH"),
    ({"environment": "LIVE"}, "ENVIRONMENT_MISMATCH"),
    ({"account_id": "B", "permitted": False}, "ACCOUNT_MISMATCH"),
    ({"permitted": 1}, "FORBIDDEN"),
    ({"trusted_source": False}, "SOURCE_UNTRUSTED"),
    ({"scope_matches": False}, "AUTH_SCOPE_MISMATCH"),
    ({"allow_options": True}, "CONFIG_UNSAFE"),
    ({"live_enabled": True}, "CONFIG_UNSAFE"),
    ({"allow_options": 0}, "CONFIG_UNSAFE"),
    ({"schema_version": "2.0.0"}, "VERSION_UNSUPPORTED"),
])
def test_context_precedes_metadata(changes, reason):
    context = replace(CONTEXT, **changes)
    with pytest.raises(Rejected, match=reason):
        preview_option({}, context=context, as_of=NOW)
    with pytest.raises(Rejected, match=reason):
        generate(context=context, templates=[{}], quote=None)


@pytest.mark.parametrize("field,bad", [
    ("security_type", "STOCK"), ("instrument_id", "OTHER"), ("underlying", "OTHER"),
    ("right", "PUT"), ("strike", 10.0), ("strike", "0.00"), ("strike", "10"),
    ("strike", "01.00"), ("strike", "1e2"), ("strike", "2.00\n"),
    ("expiry", "2026-02-29"), ("expiry", "2026-02-20T00:00:00.000Z"),
    ("expiry", "2026-2-1"), ("qty", True), ("qty_unit", "SHARE"),
    ("premium", "0.001"), ("premium", None), ("currency", "EUR"),
    ("authorization_id", "invalid"), ("intent_id", "invalid"), ("allow_options", True),
])
def test_invalid_metadata_rejects_whole_chain(field, bad):
    with pytest.raises(Rejected) as error:
        generate(templates=[STANDARD, {**ADJUSTED, field: bad}])
    assert error.value.reasons == (X,)


@pytest.mark.parametrize("field", STANDARD)
def test_each_required_field_is_enforced(field):
    with pytest.raises(Rejected) as error:
        preview({k: v for k, v in STANDARD.items() if k != field})
    assert error.value.reasons == ({"multiplier": M, "deliverable": D}.get(field, X),)


@pytest.mark.parametrize("bad", [0, 1, True, None, "0", "01", "-1", "1.5", "1000000000", "1\n"])
def test_strict_quantity_strings(bad):
    with pytest.raises(Rejected) as error:
        preview(dict(STANDARD, multiplier=bad, deliverable=dict(STANDARD["deliverable"], qty=bad)))
    assert error.value.reasons == (M, D)


@pytest.mark.parametrize("bad", [
    None, {}, [], [STANDARD["deliverable"]], {"cash": "25.00"},
    dict(STANDARD["deliverable"], cash="1.00"),
    dict(STANDARD["deliverable"], instrument_id="OTHER"),
    dict(STANDARD["deliverable"], qty_unit="CONTRACT"),
])
def test_unsupported_delivery_never_falls_back(bad):
    value = dict(STANDARD, multiplier=None, deliverable=bad, qty_unit="SHARE")
    original = deepcopy(value)
    with pytest.raises(Rejected) as error:
        preview(value)
    assert error.value.reasons == (M, D, X)
    assert value == original


@pytest.mark.parametrize("changes,reason", [
    (dict(quote=None), "QUOTE_MISSING"),
    (dict(quote=dict(QUOTE, price=10)), X),
    (dict(quote=dict(QUOTE, instrument_id="OTHER")), X),
    (dict(quote=dict(QUOTE, currency="EUR")), X),
    (dict(quote=dict(QUOTE, source="external")), "SOURCE_UNTRUSTED"),
    (dict(quote=dict(QUOTE, delayed=True)), "QUOTE_DELAYED"),
    (dict(quote=dict(QUOTE, source_time="2026-01-05T14:30:00.001Z")), "QUOTE_FUTURE"),
    (dict(quote=dict(QUOTE, source_time="2026-01-05T14:29:55.000Z")), "QUOTE_STALE"),
    (dict(as_of="2026-01-05T14:30:00.000+00:00"), X),
    (dict(as_of="2026-02-30T14:30:00.000Z"), X),
    (dict(templates=[]), "MISSING_TEMPLATE"),
    (dict(templates=[STANDARD, STANDARD]), "DUPLICATE_EXPIRY"),
    (dict(templates=[dict(STANDARD, strike="0.30")]), X),
    (dict(templates=[dict(STANDARD, strike="999999999.99")]), X),
    (dict(seed=False), X),
])
def test_no_partial_or_fabricated_grid(changes, reason):
    with pytest.raises(Rejected) as error:
        generate(**changes)
    assert error.value.reasons == (reason,)


def test_quote_age_4999_ms_and_valid_leap_day():
    rows = generate(quote=dict(QUOTE, source_time="2026-01-05T14:29:55.001Z"),
                    templates=[dict(STANDARD, expiry="2028-02-29")])
    assert len(rows) == 3


@pytest.mark.parametrize("variant,expected", [
    ({}, (O,)),
    *zip(S18["variants"], [(M,), (D,), (M, D), (M,), (M,), (D,)], strict=True),
])
def test_s17_s18_simulator_replay_has_zero_trade_effect(monkeypatch, variant, expected):
    monkeypatch.syspath_prepend(str(ROOT / "tests/contracts"))
    from simulator import Model

    changes = variant.copy()
    remove = changes.pop("remove", [])
    value = {**STANDARD, **changes}
    for key in remove:
        del value[key]
    if expected == (O,):
        payloads = [asdict(row.instrument) for row in generate()]
    else:
        with pytest.raises(Rejected) as error:
            preview(value)
        assert error.value.reasons == expected
        payloads = [value]
    model = Model()
    original = deepcopy(vars(model))
    for payload in payloads:
        for _ in range(2):
            assert model.receive(payload) == expected[0]
            assert tuple(model.rejections[-1]) == expected
            assert {**vars(model), "rejections": []} == original
