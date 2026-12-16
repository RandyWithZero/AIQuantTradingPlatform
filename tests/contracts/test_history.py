"""Synthetic H7 proof histories. A restart here copies only the model state."""
from copy import deepcopy

import pytest

from journal_fixture import journal_fixture
from recovery import reconcile
from test_recovery import COLLISION, P1, disputed, source, start, state
from test_vectors import digest


def view(b, count, *, snapshot="read-1", cut=13, barrier=None, second=11, prior=None,
         status=None, page_size=1):
    s = source(b, count)
    s.snapshot, s.page_size = snapshot, page_size
    s.committed = tuple(range(1, cut + 1))
    s.watermark, s.barrier = cut, cut if barrier is None else barrier
    if count == 2:
        s.matches[1].update(position=second, match=f"match{second}")
    if status is not None:
        s.status = status
    return journal_fixture(s, prior=prior)


def hold(b, s, reason=None):
    before = deepcopy(vars(b))
    reasons = []
    assert reconcile(b, s, s.packet(), diagnostics=reasons) == "HOLD"
    assert len(reasons) == 1
    if reason:
        assert reasons == [reason]
    assert b.frozen
    for key, value in before.items():
        if key not in ("frozen", "unknown_since"):
            assert vars(b)[key] == value, key


def accept(b, s, expected):
    assert reconcile(b, s, s.packet()) == "MATCHED"
    assert state(b) == expected and b.watermark == s.watermark
    assert len(b.batches) == expected[-1]


OPEN = (1000, 0, 100, 0)
ONE = (960, 4, 60, 1)
TWO = (920, 8, 20, 2)


@pytest.mark.parametrize("terminal", ["CANCELLED", "REJECTED"])
@pytest.mark.parametrize("snapshot", ["read-1", "another"])
def test_open_cannot_change_at_fixed_cut(terminal, snapshot):
    b = start()
    old = view(b, 0)
    accept(b, old, OPEN)
    b = deepcopy(b)
    hold(b, view(b, 0, snapshot=snapshot, status=terminal))
    assert not b.releases and state(b) == OPEN


@pytest.mark.parametrize("snapshot,cut", [("read-1", 13), ("another", 13), ("another", 14)])
def test_no_retroactive_second_fill(snapshot, cut):
    b = disputed()
    old = view(b, 1)
    accept(b, old, ONE)
    b = deepcopy(b)
    hold(b, view(b, 2, snapshot=snapshot, cut=cut, prior=old))
    assert state(b) == ONE


@pytest.mark.parametrize("cut", [13, 14])
def test_unchanged_balances_do_not_prove_unchanged_history(cut):
    b = start()
    old = view(b, 1)
    accept(b, old, ONE)
    changed = view(b, 1, snapshot="new", cut=cut, prior=old)
    changed.matches[0]["match"] = "different-match"
    hold(b, journal_fixture(changed, prior=old))
    assert state(b) == ONE


def test_extension_preserves_non_economic_prefix_as_well():
    b = start()
    old = view(b, 1)
    accept(b, old, ONE)
    # Forgetting the original barrier changes record 13 to a marker.
    hold(b, view(b, 2, snapshot="new", cut=15, second=14))
    later = view(b, 2, snapshot="new", cut=15, second=14, prior=old)
    assert later.records[:13] == old.records
    for _ in range(3):
        b = deepcopy(b)
        accept(b, later, TWO)
    assert len(b.confirmations) == 2


def test_repage_requires_a_distinct_snapshot_and_preserves_every_old_pin():
    b = start()
    old = view(b, 2)
    accept(b, old, TWO)
    hold(b, view(b, 2, page_size=2), "SNAPSHOT_REBOUND")
    repaged = view(b, 2, snapshot="read-2", page_size=2)
    assert old.packet()[0]["counts"]["fills"] == (2, 2)
    assert repaged.packet()[0]["counts"]["fills"] == (1, 2)
    accept(b, repaged, TWO)
    b = deepcopy(b)
    accept(b, old, TWO)
    hold(b, view(b, 2, page_size=2), "SNAPSHOT_REBOUND")
    pins = list(b.confirmations.values())
    assert len(pins) == 2 and pins[0].manifest != pins[1].manifest
    assert pins[0].business == pins[1].business


def test_id_cannot_be_reused_even_for_a_consistent_extension():
    b = start()
    old = view(b, 1)
    accept(b, old, ONE)
    hold(b, view(b, 2, cut=15, second=14, prior=old))


@pytest.mark.parametrize("field,bad", [
    ("generation", "journal-2"), ("query", "open-only"), ("snapshot", ""),
    ("scope", ("SIMULATOR", "B", "LOCAL_SIM", "sim1")),
    ("scope", ("SIMULATOR", "A", "LOCAL_SIM", "sim2")),
    ("scope", ("PAPER", "A", "LOCAL_SIM", "sim1")),
    ("version", 1), ("applied", None), ("anchor", None), ("records", ()),
])
def test_missing_or_foreign_context(field, bad):
    b = start()
    s = view(b, 2)
    setattr(s, field, bad)
    hold(b, s)


@pytest.mark.parametrize("fault", ["missing", "future", "behind", "generation", "float"])
def test_every_projection_must_be_exactly_at_cut(fault):
    b = start(sealed=True)
    s = view(b, 0, cut=3)
    if fault == "missing":
        del s.applied["fills"]
    else:
        s.applied["fills"] = ("other" if fault == "generation" else s.generation,
                              {"future": 4, "behind": 2, "generation": 3, "float": 3.0}[fault])
    hold(b, s)


@pytest.mark.parametrize("field", ["outcome_at", "barrier", "watermark", "match",
                                   "committed", "record", "status_at"])
@pytest.mark.parametrize("invalid", ["boolean", "float", "fraction", "zero", "negative", "text"])
def test_only_integer_log_positions(field, invalid):
    b = start()
    s = view(b, 2, status="CANCELLED")
    value = {"committed": 1, "record": 1, "match": 11}.get(field, getattr(s, field, None))
    bad = {"boolean": True, "float": float(value), "fraction": value - 0.5,
           "zero": 0, "negative": -1, "text": str(value)}[invalid]
    if field == "committed":
        s.committed = (bad, *s.committed[1:])
    elif field == "record":
        s.records[0]["position"] = bad
        s.anchor = digest(s.records)
    elif field == "match":
        s.matches[1]["position"] = bad
        journal_fixture(s)
    else:
        setattr(s, field, bad)
    hold(b, s)


def test_fractional_seal_barrier_cannot_release():
    b = start(sealed=True)
    hold(b, view(b, 0, cut=3, barrier=2.5), "INVALID_POSITION")
    assert not b.releases and state(b) == OPEN


@pytest.mark.parametrize("pos", [7, 8, 11, 12, 13])
@pytest.mark.parametrize("field", ["kind", "identity", "content"])
def test_rehashed_source_must_resolve_reference(pos, field):
    b = start()
    s = view(b, 2, status="CANCELLED")
    s.records[pos - 1][field] = "unrelated"
    s.anchor = digest(s.records)
    hold(b, s)


@pytest.mark.parametrize("pos", [7, 8, 10, 14])
def test_wrong_match_reference(pos):
    b = start()
    hold(b, view(b, 2, barrier=10, second=pos))


@pytest.mark.parametrize("pos", [11, 13])
def test_new_independent_match_after_barrier_through_cut_is_valid(pos):
    b = start()
    s = view(b, 2, barrier=10, second=pos)
    accept(b, s, TWO)
    accept(deepcopy(b), s, TWO)


def test_post_barrier_match_does_not_validate_pre_barrier_callback():
    b = disputed()
    hold(b, view(b, 2, barrier=10), "CALLBACK_BEFORE_MATCH")
    assert state(b) == ONE
    # A later record cannot retroactively validate an X already disputed but absent at W.
    old = view(b, 1)
    accept(b, old, ONE)
    hold(b, view(b, 2, snapshot="next", cut=15, second=14, prior=old))


def test_new_dispute_requires_a_new_barrier_after_previous_cut():
    b = start()
    old = view(b, 2, barrier=10)
    accept(b, old, TWO)
    assert b.fill(P1) == "DUPLICATE"
    assert b.fill(COLLISION) == "QUARANTINE"
    hold(b, old)
    hold(b, view(b, 2, snapshot="another", barrier=10), "NEW_BARRIER_REQUIRED")
    fresh = view(b, 2, snapshot="fresh", cut=14, prior=old)
    accept(b, fresh, TWO)


def test_new_terminal_record_after_cut_releases_only_once():
    b = start()
    old = view(b, 0)
    accept(b, old, OPEN)
    later = view(b, 0, snapshot="new", cut=15, status="CANCELLED", prior=old)
    for _ in range(3):
        accept(b, later, (1000, 0, 0, 0))
    assert sum(entry[0] == "RELEASE" for entry in b.audit) == 1
    hold(b, view(b, 0, snapshot="reopened", cut=16, prior=later))


def test_no_post_seal_matches_even_after_barrier():
    b = start(sealed=True)
    s = view(b, 0, barrier=3)
    s.matches = view(start(), 1).matches
    hold(b, journal_fixture(s), "MATCH_AFTER_SEAL")
    assert not b.releases and state(b) == OPEN


@pytest.mark.parametrize("missing", ["table", "audit", "old-version"])
def test_restart_with_missing_evidence_must_not_infer_history(missing):
    b = start()
    old = view(b, 1)
    accept(b, old, ONE)
    b = deepcopy(b)
    if missing == "table":
        b.confirmations.clear()
    elif missing == "audit":
        b.audit.clear()
    else:
        b.audit = [("H7", digest(old.packet()), 13)]
        del b.confirmations
    hold(b, view(b, 2, snapshot="new", cut=15, second=14, prior=old))


def test_failed_commit_cannot_pin_a_new_snapshot():
    b = start()
    old = view(b, 1)
    accept(b, old, ONE)
    new = view(b, 2, snapshot="new", cut=15, second=14, prior=old)
    before = deepcopy(vars(b))
    with pytest.raises(RuntimeError, match="H5"):
        reconcile(b, new, new.packet(), abort=True)
    assert vars(b) == before
    accept(b, new, TWO)


def test_same_generation_second_cut_may_confirm_a_post_barrier_append():
    b = start()
    first = view(b, 1, cut=10)
    accept(b, first, ONE)
    later = view(b, 2, snapshot="after", barrier=10, prior=first)
    accept(b, later, TWO)
    accept(deepcopy(b), later, TWO)


@pytest.mark.parametrize("fault", ["identity", "basis", "row"])
def test_source_layout_must_project_the_same_business_streams(fault):
    from recovery import Source

    class InconsistentSource(Source):
        def packet(self):
            manifest, pages = super().packet()
            if fault == "identity":
                manifest["snapshot"] = "other"
            elif fault == "basis":
                pages[-1]["generation"] = "other"
            else:
                pages[-2]["rows"][0][1] = "1.00"
            manifest["hashes"] = [digest(p) for p in pages]
            return manifest, pages

    b = start()
    s = InconsistentSource(**vars(view(b, 2)))
    hold(b, s)


def two_barriers(b, revision, *, selected=13, prior=None):
    short = view(b, 1, cut=10, snapshot="short", prior=prior)
    short.revision = revision
    journal_fixture(short, prior=prior)
    full = view(b, 2, snapshot="full", prior=short)
    full.barrier = selected
    return short, full


@pytest.mark.parametrize("selected", [10, 13])
@pytest.mark.parametrize("second", [None, COLLISION, dict(P1, payload=dict(P1["payload"], price="9.99"))])
def test_no_later_barrier_can_move_an_early_callback(selected, second):
    b = start()
    assert b.fill(P1) == "BOOKED"
    seed = view(b, 1, cut=9, snapshot="seed")
    accept(b, seed, ONE)
    assert b.fill(COLLISION) == "QUARANTINE"
    early = view(b, 2, cut=11, barrier=10, prior=seed)
    hold(b, early, "CALLBACK_BEFORE_MATCH")
    b = deepcopy(b)
    if second:
        assert b.fill(second) == "QUARANTINE"
        assert b.revision == 2
    _, full = two_barriers(b, 1, selected=selected, prior=seed)
    assert full.records[:11] == early.records
    if selected == 10 and second:
        hold(b, full)  # Selected record no longer covers the latest revision.
    else:
        hold(b, full, "CALLBACK_BEFORE_MATCH")
    assert state(b) == ONE and b.watermark == 9 and len(b.confirmations) == 1


@pytest.mark.parametrize("first", [0, 1, 2])
def test_each_dispute_has_its_own_earliest_covering_barrier(first):
    b = start()
    assert b.fill(P1) == "BOOKED"
    assert b.fill(dict(P1, payload=dict(P1["payload"], price="9.99"))) == "QUARANTINE"
    assert b.fill(COLLISION) == "QUARANTINE"
    assert b.fill(COLLISION) == "QUARANTINE"
    _, full = two_barriers(b, first)
    assert [r.revision for r in b.callback_links.values()] == [0, 1, 2, 3]
    if first == 2:
        hold(b, full, "CALLBACK_BEFORE_MATCH")
    else:
        accept(b, full, TWO)
        accept(deepcopy(b), full, TWO)


@pytest.mark.parametrize("fault", ["version", "index", "missing", "reordered", "changed", "regression"])
def test_lost_or_contradictory_callback_history_is_not_inferred(fault):
    b = disputed()
    _, full = two_barriers(b, 0)
    if fault == "version":
        del b.callback_proof_version
    elif fault == "index":
        del b.callback_links
    elif fault == "missing":
        del b.callback_links[2]
    elif fault == "reordered":
        b.audit[1], b.audit[2] = b.audit[2], b.audit[1]
    elif fault == "changed":
        b.audit[1][0]["payload"]["source_sequence"] = "99"
    else:
        row = deepcopy(full.records[9])
        row.update(position=9, identity="barrier-9")
        row["content"]["revision"] = 1
        full.records = (*full.records[:8], row, *full.records[9:])
        full.anchor = digest(full.records)
    hold(b, full)
    assert state(b) == ONE


@pytest.mark.parametrize("selected", [10, 13])
@pytest.mark.parametrize("staged", [False, True])
def test_trial_resolution_and_append_commit_together(selected, staged):
    b = start()
    assert b.fill(P1) == "BOOKED"
    assert b.fill(dict(P1, payload=dict(P1["payload"], price="9.99"))) == "QUARANTINE"
    short, full = two_barriers(b, 1, selected=selected)
    if staged:
        accept(b, short, ONE)
        b = deepcopy(b)
    else:
        assert b.unresolved == {"fill-5"}
    bad = deepcopy(full)
    bad.totals["cash"] = "921.00"
    hold(b, bad, "CASH_MISMATCH")
    before = deepcopy(vars(b))
    packet = full.packet()
    packet[1].pop()
    reasons = []
    assert reconcile(b, full, packet, diagnostics=reasons) == "HOLD"
    assert reasons == ["MISSING_PAGE"] and vars(b) == before
    with pytest.raises(RuntimeError, match="H5 before commit"):
        reconcile(b, full, full.packet(), abort=True)
    assert vars(b) == before and state(b) == ONE
    for _ in range(3):
        b = deepcopy(b)
        accept(b, full, TWO)
        assert not b.unresolved and not b.awaiting and not b.releases


@pytest.mark.parametrize("early", [True, False])
@pytest.mark.parametrize("pos", [8, 11])
def test_before_mapping_callback_is_evidence_without_effective_keys(early, pos):
    b = start(ack=False)
    if early:
        assert b.fill(P1) == "QUARANTINE"
        assert not b.events and not b.messages and not b.mapped
        b = deepcopy(b)
    s = view(b, 1, barrier=10)
    s.matches[0]["position"] = pos
    journal_fixture(s)
    if early and pos == 11:
        hold(b, s, "CALLBACK_BEFORE_MATCH")
        assert not b.confirmations and not b.mapped and state(b) == OPEN
    else:
        accept(b, s, ONE)
        assert b.fill(P1) == "DUPLICATE" and state(b) == ONE


def test_absent_premapping_callback_cannot_be_replayed_as_fresh_after_mapping():
    b = start(ack=False)
    assert b.fill(P1) == "QUARANTINE"
    accept(b, view(b, 0), OPEN)
    assert b.fill(P1) == "QUARANTINE"
    assert not b.events and not b.messages and state(b) == OPEN


def test_missing_second_dispute_never_partially_resolves_the_first():
    b = start()
    assert b.fill(P1) == "BOOKED"
    assert b.fill(dict(P1, payload=dict(P1["payload"], price="9.99"))) == "QUARANTINE"
    assert b.fill(COLLISION) == "QUARANTINE"
    hold(b, view(b, 1), "DISPUTE_NOT_RESOLVED")
    assert len(b.unresolved) == 2 and state(b) == ONE
    accept(b, view(b, 2), TWO)


def test_a_previously_confirmed_barrier_does_not_cover_a_later_callback():
    from test_recovery import LATE

    b = start()
    old = view(b, 1, cut=10)
    accept(b, old, ONE)
    assert b.fill(LATE) == "BOOKED"
    full = view(b, 2, snapshot="full", prior=old)
    damaged = deepcopy(b)
    damaged.audit[0] = (*damaged.audit[0][:2], 13)
    hold(damaged, full, "MISSING_HISTORY")
    accept(b, full, TWO)


def remove_link(b, ordinal, missing):
    if missing in ("audit", "both"):
        b.audit[ordinal - 1] = b.audit[ordinal - 1][:2]
    if missing in ("index", "both"):
        del b.callback_links[ordinal]


@pytest.mark.parametrize("missing", ["both", "index", "audit", "intact"])
@pytest.mark.parametrize("repeat", [1, 3])
def test_first_dispute_link_cannot_be_replaced_by_redelivery(missing, repeat):
    b = start()
    assert b.fill(P1) == "BOOKED"
    seed = view(b, 1, cut=9, snapshot="seed")
    accept(b, seed, ONE)
    assert b.fill(COLLISION) == "QUARANTINE"
    assert b.callback_links[3].revision == 1
    short = view(b, 1, cut=10, prior=seed)
    for _ in range(repeat):
        b = deepcopy(b)
        assert b.fill(COLLISION) == "QUARANTINE"
    assert b.callback_links[4].revision == 2
    remove_link(b, 3, missing)
    original = deepcopy(b.audit)
    reason = {"intact": "CALLBACK_BEFORE_MATCH", "index": "INVALID_CALLBACK_LINK",
              "audit": "MISSING_CALLBACK_HISTORY", "both": "MISSING_CALLBACK_HISTORY"}[missing]
    for cut in (13, 15):
        b = deepcopy(b)
        s = view(b, 2, cut=cut, prior=short, snapshot=f"full-{cut}")
        hold(b, s, reason)
        assert b.watermark == 9 and len(b.confirmations) == 1
        assert b.audit == original and b.unresolved == {"fill-5-other"}
        assert state(b) == ONE and not b.releases
        short = s


def test_missing_link_cannot_be_repaired_by_a_fresh_callback_or_barrier():
    b = start()
    assert b.fill(P1) == "BOOKED"
    seed = view(b, 1, cut=9, snapshot="seed")
    accept(b, seed, ONE)
    assert b.fill(COLLISION) == "QUARANTINE"
    prior = view(b, 1, cut=10, prior=seed)
    remove_link(b, 3, "both")
    damaged = deepcopy(b.audit[2])
    for cut in (13, 14, 15):
        b = deepcopy(b)
        assert b.fill(COLLISION) == "QUARANTINE"
        prior = view(b, 2, cut=cut, prior=prior, snapshot=f"renew-{cut}")
        hold(b, prior, "MISSING_CALLBACK_HISTORY")
        assert b.audit[2] == damaged and 3 not in b.callback_links
        assert state(b) == ONE and b.watermark == 9 and len(b.confirmations) == 1
        assert b.unresolved == {"fill-5-other"}


@pytest.mark.parametrize("kind", ["pre-map", "booked", "price", "status", "waiting"])
def test_missing_link_on_any_required_delivery_blocks_even_a_consistent_source(kind):
    from test_recovery import CHAIN, LATE, event

    b = start(ack=kind != "pre-map")
    if kind == "pre-map":
        assert b.fill(P1) == b.fill(P1) == "QUARANTINE"
        ordinal = 1
    else:
        assert b.fill(P1) == "BOOKED"
        if kind == "booked":
            assert b.fill(P1) == "DUPLICATE"
            ordinal = 1
        elif kind == "status":
            clash = dict(CHAIN[3], event_id=P1["event_id"])
            assert b.fill(clash) == b.fill(clash) == "QUARANTINE"
            ordinal = 2
        else:
            bad = event(7, 27, "fill-5", price="9.99")
            assert b.fill(bad) == "EXECUTION_CONFLICT"
            if kind == "waiting":
                assert b.fill(LATE) == b.fill(LATE) == "QUARANTINE"
                ordinal = 3
            else:
                assert b.fill(bad) == "EXECUTION_CONFLICT"
                ordinal = 2
    s = view(b, 2)
    accept(deepcopy(b), s, TWO)
    remove_link(b, ordinal, "both")
    hold(deepcopy(b), s, "MISSING_CALLBACK_HISTORY")


@pytest.mark.parametrize("fault", ["legacy", "table", "receipt", "wrong-row", "event", "result"])
def test_receipt_protects_intake_context_and_original_disposition(fault):
    b = disputed()
    s = view(b, 2)
    remove_link(b, 2, "both")
    if fault == "legacy":
        b.callback_proof_version = 1
    elif fault == "table":
        del b.delivery_receipts
    elif fault == "receipt":
        del b.delivery_receipts[2]
    elif fault == "wrong-row":
        b.delivery_receipts[2] = b.delivery_receipts[3]
    elif fault == "event":
        b.audit[1][0]["causation_id"] = P1["event_id"]
    else:
        b.audit[1] = (b.audit[1][0], "DUPLICATE")
    hold(deepcopy(b), s)


def test_unbound_then_valid_delivery_and_duplicate_do_not_require_spurious_links():
    from test_recovery import CHAIN, event

    b = start()
    wrong_cause = dict(P1, causation_id=CHAIN[0]["event_id"])
    wrong_intent = event(5, 25, "fill-5", intent_id=CHAIN[0]["payload"]["signal_id"])
    for bad in (wrong_cause, wrong_intent):
        assert b.fill(bad) == "QUARANTINE"
    assert not b.events and not b.messages and not b.callback_links
    assert b.fill(CHAIN[3]) == "STATUS"
    assert b.fill(P1) == "BOOKED"
    assert b.fill(P1) == "DUPLICATE"
    assert b.fill(event(7, 27, "fill-5")) == "DUPLICATE"
    assert [len(entry) for entry in b.audit] == [2, 2, 2, 3, 2, 2]
    assert set(b.callback_links) == {4}
    s = view(b, 2)
    accept(deepcopy(b), s, TWO)
    b.callback_links[5] = b.callback_links[4]
    hold(b, s, "UNEXPECTED_CALLBACK_LINK")


def test_delivery_before_acceptance_does_not_gain_a_binding_on_recovery():
    from simulator import Model, ORDER, REF

    b = Model()
    assert b.receive(ORDER) == "NEW" and b.claim_attempt(REF, 1)
    assert b.fill(P1) == "QUARANTINE"
    assert b.delivery_receipts[1].accepted is None and not b.callback_links
    assert b.gateway(REF, 1, b.attempt) == "STALE_FENCE"
    assert b.seal(b.attempt, authorized=True)
    accept(deepcopy(b), view(b, 0, cut=3), (1000, 0, 0, 0))


def test_unmapped_status_keeps_its_original_binding_after_recovery():
    from test_recovery import CHAIN

    b = start(ack=False)
    assert b.fill(CHAIN[3]) == "QUARANTINE"
    assert not b.delivery_receipts[1].mapped and not b.callback_links
    s = view(b, 1)
    accept(b, s, ONE)
    assert b.fill(CHAIN[3]) == "STATUS"
    assert b.delivery_receipts[3].mapped and not b.callback_links
    accept(deepcopy(b), s, ONE)


def test_replay_cannot_overwrite_a_receipt_after_truncated_audit():
    b = start()
    assert b.fill(P1) == "BOOKED" and b.fill(COLLISION) == "QUARANTINE"
    b.audit.pop()
    original = deepcopy((b.delivery_receipts, b.callback_links))
    assert b.fill(COLLISION) == "QUARANTINE"
    assert b.frozen and b.inbox == [COLLISION]
    assert (b.delivery_receipts, b.callback_links) == original
    hold(b, view(b, 2))


@pytest.mark.parametrize("check_first", [False, True])
@pytest.mark.parametrize("missing", ["audit", "index", "both", "receipt"])
def test_callback_cannot_bypass_broken_history(check_first, missing):
    from test_recovery import LATE

    b = start()
    assert b.fill(P1) == "BOOKED"
    seed = view(b, 1, cut=9, snapshot="seed")
    accept(b, seed, ONE)
    if missing == "receipt":
        del b.delivery_receipts[1]
    else:
        remove_link(b, 1, missing)
    b.frozen, b.unknown_since = False, None
    s = view(b, 2, prior=seed)
    if check_first:
        hold(b, s)
    before = deepcopy(vars(b))
    for i in (1, 2):
        b = deepcopy(b)
        assert b.fill(LATE) == "QUARANTINE"
        assert b.inbox == [LATE] * i and b.frozen
        hold(b, s)
        for key, value in before.items():
            if key not in ("frozen", "unknown_since", "inbox"):
                assert vars(b)[key] == value, key
        assert state(b) == ONE and len(b.batches) == 1


def test_complete_callback_history_can_book_late_fill_while_frozen():
    from test_recovery import LATE

    b = start()
    assert b.fill(P1) == "BOOKED"
    assert reconcile(b, None, None) == "HOLD"
    b = deepcopy(b)
    assert b.fill(LATE) == "BOOKED"
    assert b.fill(LATE) == "DUPLICATE"
    assert b.frozen and not b.inbox
    accept(b, view(b, 2), TWO)


@pytest.mark.parametrize("keys", [set(), {"other"}, None])
def test_open_missing_hold_cannot_advance_cut(keys):
    b = start()
    b.releases, b.reserved = keys, 0
    hold(b, view(b, 0))
    assert not b.watermark and not b.confirmations


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED"])
@pytest.mark.parametrize("damage", [
    "key", "extra", "no-key", "missing-audit", "duplicate", "audit-key", "audit-cut",
    "allocation", "balance", "missing-proof", "reservation_id", "original", "amount",
    "leaves", "status", "watermark", "all-release-evidence",
])
def test_terminal_never_recreates_contradictory_release(status, damage):
    from dataclasses import replace

    b = start()
    s = view(b, 1, status=status)
    accept(b, s, (960, 4, 0, 1))
    rid = b.attempt.reservation_id
    if damage == "key":
        b.releases = {"other"}
    elif damage == "extra":
        b.releases.add("other")
    elif damage == "no-key":
        b.releases.clear()
    elif damage == "missing-audit":
        b.audit.pop()
    elif damage == "duplicate":
        b.audit.append(b.audit[-1])
    elif damage == "audit-key":
        b.audit[-1] = ("RELEASE", "other", s.watermark)
    elif damage == "audit-cut":
        b.audit[-1] = ("RELEASE", rid, s.watermark - 1)
    elif damage == "allocation":
        b.allocations[rid] = 60
    elif damage == "balance":
        b.reserved = 60
    elif damage == "all-release-evidence":
        b.releases.clear()
        b.audit.pop()
        b.release_proof = None
        b.reserved = 60
    elif damage == "missing-proof":
        b.release_proof = None
    else:
        b.release_proof = replace(b.release_proof, **{damage: 99})
    for _ in range(2):
        b = deepcopy(b)
        hold(b, s)


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED"])
def test_partial_terminal_releases_only_unfilled_quantity(status):
    b = start()
    s = view(b, 1, status=status)
    for snapshot in ("read-1", "read-1", "read-2"):
        b = deepcopy(b)
        s.snapshot = snapshot
        accept(b, s, (960, 4, 0, 1))
        proof = b.release_proof
        assert (proof.original, proof.leaves, proof.amount, proof.status) == (100, 6, 60, status)
        assert b.releases == {b.attempt.reservation_id}
        assert [a for a in b.audit if a[0] == "RELEASE"] == [
            ("RELEASE", b.attempt.reservation_id, s.watermark)]
    b.confirmations = dict(reversed(b.confirmations.items()))
    later = view(b, 1, cut=15, prior=s, snapshot="later", status=status)
    journal_fixture(later, prior=s, status_at=s.status_at)
    accept(b, later, (960, 4, 0, 1))
    assert b.release_proof == proof and sum(a[0] == "RELEASE" for a in b.audit) == 1
    hold(b, view(b, 1, cut=17, prior=later, snapshot="changed", status="REJECTED"))


@pytest.mark.parametrize("fault", ["missing", "before-fill", "wrong-status", "no-page"])
def test_expiry_requires_source_status_after_matches(fault):
    b = start()
    b.now = 60001
    s = view(b, 1, status="EXPIRED")
    if fault == "missing":
        s.status_at = None
    elif fault == "before-fill":
        journal_fixture(s, status_at=7)
    elif fault == "wrong-status":
        s.records[s.status_at - 1]["content"]["status"] = "CANCELLED"
        s.anchor = digest(s.records)
    else:
        packet = s.packet()
        packet[1].pop()
        assert reconcile(b, s, packet) == "HOLD"
    if fault != "no-page":
        hold(b, s)
    assert state(b) == OPEN and not b.releases and not b.confirmations


@pytest.mark.parametrize("field", ["attempts", "orders", "mapped", "pending", "outbox"])
@pytest.mark.parametrize("damage", [None, {"foreign"}])
@pytest.mark.parametrize("cut", [3, 13])
def test_seal_needs_readable_local_ownership(field, damage, cut):
    b = start(sealed=True)
    s = view(b, 0, cut=cut)
    setattr(b, field, damage)
    for _ in range(2):
        b = deepcopy(b)
        hold(b, s)
        assert state(b) == OPEN and not b.watermark and not b.releases and not b.confirmations


@pytest.mark.parametrize("first", [False, True], ids=["direct", "H7-first"])
@pytest.mark.parametrize("fault", [
    "E", "M", "single-M", "E-cancel", "M-cancel", "cash", "batch", "posted", "shares",
    "releases", "audit", "outcome", "CANCELLED-all", "CANCELLED-key", "EXPIRED-all",
    "EXPIRED-key", "snapshot-X", "callback-X", "extra-M", "status-E", "mapped",
])
def test_inconsistent_local_facts_block_both_writers(fault, first):
    from test_recovery import CHAIN, LATE, ROGUE, event

    b = start()
    incoming = LATE
    assert b.fill(P1) == "BOOKED"
    s = view(b, 1)
    if fault in ("E", "M", "single-M", "E-cancel", "M-cancel"):
        if fault == "single-M":
            alias = event(7, 27, P1["payload"]["execution_id"])
        else:
            s = view(b, 2)
            accept(b, s, TWO)
            alias = LATE
        assert b.fill(alias) == "DUPLICATE"
        if fault.startswith("E"):
            del b.events[alias["event_id"]]
            incoming = event(7, 29, "fill-rogue", qty_delta="2")
        else:
            del b.messages[("LOCAL_SIM", alias["payload"]["report_id"])]
            incoming = ROGUE
        if fault.endswith("-cancel"):
            s = view(b, 2, cut=15, snapshot="end", status="CANCELLED", prior=s)
    elif fault.startswith(("CANCELLED", "EXPIRED")):
        s = view(b, 1, status=fault.split("-")[0])
        accept(b, s, (960, 4, 0, 1))
        b.releases.clear()
        b.reserved = 60
        if fault.endswith("-all"):
            b.release_proof = None
            b.audit.pop()
    elif fault == "cash":
        from decimal import Decimal
        b.cash -= Decimal("0.01")
    elif fault == "batch":
        b.batches.clear()
    elif fault == "posted":
        b.batches[next(iter(b.batches))] = (40, -39)
    elif fault == "shares":
        b.shares = 3
    elif fault == "releases":
        b.releases = None
    elif fault == "audit":
        b.audit.append(("RELEASE", b.attempt.reservation_id, 13))
    elif fault == "outcome":
        b.outcome_at = None
    elif fault == "snapshot-X":
        s = view(b, 2)
        accept(b, s, TWO)
        # Even balanced local edits cannot replace a previously confirmed execution.
        key = ("LOCAL_SIM", LATE["payload"]["execution_id"])
        b.fills[key]["price"] = "9.00"
        b.batches[key] = (36, -36)
        b.cash += 4
    elif fault == "callback-X":
        b.fills.clear()
    elif fault == "extra-M":
        b.messages[("LOCAL_SIM", "foreign")] = {}
    elif fault == "status-E":
        assert b.fill(CHAIN[3]) == "STATUS"
        del b.events[CHAIN[3]["event_id"]]
    else:
        b.mapped.clear()
    if first:
        hold(b, s)
    b = deepcopy(b)
    original = deepcopy(vars(b))
    assert b.fill(incoming) == "QUARANTINE"
    assert b.frozen and b.inbox == [incoming]
    hold(b, s)
    for field, value in original.items():
        if field not in ("inbox", "frozen", "unknown_since"):
            assert vars(b)[field] == value, field


def test_intact_duplicate_alias_allows_terminal_extension_once():
    from test_recovery import LATE

    b = start()
    assert b.fill(P1) == "BOOKED"
    s = view(b, 2)
    accept(b, s, TWO)
    assert b.fill(LATE) == "DUPLICATE"
    end = view(b, 2, cut=15, snapshot="end", status="CANCELLED", prior=s)
    for _ in range(2):
        b = deepcopy(b)
        accept(b, end, (920, 8, 0, 2))
        assert b.fill(LATE) == "DUPLICATE"
        assert b.release_proof.amount == 20 and sum(a[0] == "RELEASE" for a in b.audit) == 1


@pytest.mark.parametrize("origin", ["collision-W0", "collision-W10", "premap-W10"])
@pytest.mark.parametrize("operation", ["callback", "CANCELLED", "EXPIRED"])
@pytest.mark.parametrize("lost", [False, True])
def test_pending_disputes_require_positive_adjudication(origin, operation, lost):
    from test_recovery import LATE

    collision = origin.startswith("collision")
    b = start(ack=collision)
    if collision:
        assert b.fill(P1) == "BOOKED" and b.fill(COLLISION) == "QUARANTINE"
        assert b.unresolved
    else:
        assert b.fill(P1) == "QUARANTINE" and b.awaiting
    baseline = ONE if collision else OPEN
    prior = None
    if origin.endswith("W10"):
        prior = view(b, int(collision), cut=10)
        accept(b, prior, baseline)
        assert b.absent_disputes
    b = deepcopy(b)
    if lost:
        (b.unresolved if collision else b.awaiting).clear()
    if operation == "callback":
        incoming = LATE if collision else P1
        before = deepcopy(vars(b))
        assert b.fill(incoming) == "QUARANTINE"
        if lost:
            assert b.inbox == [incoming]
            for field, value in before.items():
                if field not in ("inbox", "frozen", "unknown_since"):
                    assert vars(b)[field] == value, field
        else:
            assert not b.inbox and b.awaiting
    else:
        terminal = view(b, int(collision), status=operation, prior=prior, snapshot="end")
        hold(b, terminal, "INVALID_DISPUTE_HISTORY" if lost else "TERMINAL_WITH_DISPUTE")
    assert state(b) == baseline and not b.releases
    assert b.watermark == (10 if prior else 0) and len(b.confirmations) == int(bool(prior))


@pytest.mark.parametrize("terminal", ["CANCELLED", "EXPIRED"])
def test_proven_dispute_resolution_survives_h5_restart_and_redelivery(terminal):
    from test_recovery import LATE

    b = start()
    assert b.fill(P1) == "BOOKED" and b.fill(COLLISION) == "QUARANTINE"
    s = view(b, 2, status=terminal)
    with pytest.raises(RuntimeError, match="H5 before commit"):
        reconcile(b, s, s.packet(), abort=True)
    assert b.unresolved and not b.confirmations and not b.releases and state(b) == ONE
    for _ in range(2):
        b = deepcopy(b)
        accept(b, s, (920, 8, 0, 2))
        assert not b.unresolved and not b.awaiting and b.release_proof.amount == 20
        assert b.fill(LATE) == "DUPLICATE"
        assert sum(row[0] == "RELEASE" for row in b.audit) == 1


@pytest.mark.parametrize("damage", ["disputes", "absent_disputes", "awaiting-price"])
def test_dispute_economics_and_absence_must_match_the_original_history(damage):
    premap = damage == "awaiting-price"
    b = start(ack=not premap)
    if premap:
        assert b.fill(P1) == "QUARANTINE"
    else:
        assert b.fill(P1) == "BOOKED" and b.fill(COLLISION) == "QUARANTINE"
    prior = view(b, int(not premap), cut=10)
    accept(b, prior, OPEN if premap else ONE)
    b = deepcopy(b)
    if premap:
        next(iter(b.awaiting.values()))["price"] = "9.01"
    else:
        index = getattr(b, damage)
        assert index
        index.clear()
    hold(b, view(b, int(not premap), prior=prior, snapshot="new"), "INVALID_DISPUTE_HISTORY")
    assert b.fill(P1) == "QUARANTINE" and b.inbox == [P1]
    assert state(b) == (OPEN if premap else ONE) and b.watermark == 10
