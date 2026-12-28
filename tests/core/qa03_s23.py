"""S23 account reads. No order, PA input, second ledger or option inference."""

from contextlib import contextmanager
from dataclasses import dataclass, replace

import psycopg
import pytest

from backend.core.contracts import SCOPE
from backend.core.s23 import OptionPosition
from backend.risk.model import Portfolio
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.risk.conftest import ctx, qa, vectors  # noqa: F401


def _require(condition, reason):
    if not condition:
        raise RuntimeError("BLOCKED:S23_" + reason)


def _opening(ctx):
    book = ctx.portfolio
    mandate = ctx.mandate
    _require(type(book) is Portfolio and book.complete is True
             and book.scope == mandate.scope == SCOPE
             and (mandate.instrument, mandate.security_type) == ("SYNTH", "STOCK")
             and book.currency == mandate.currency == "USD"
             and type(book.snapshot_id) is str and book.snapshot_id.strip()
             and type(book.as_of) is str and book.as_of and book.as_of == ctx.now
             and type(book.shares) is int, "STOCK_OPENING")
    return book


def _shares(opening, relation, rows):
    _require(type(rows) is list and len(rows) == 1 and type(rows[0]) is tuple
             and len(rows[0]) == 3 and rows[0][:2] == relation
             and all(type(v) is int for v in rows[0]) and rows[0][2] >= 0, "STOCK_BATCH_EVIDENCE")
    if rows[0][2]:
        raise AssertionError("S23_UNEXPECTED_STOCK_BATCH", rows[0][2])
    # No legitimate fills in S23. Preserve the measured opening, even if nonzero.
    return opening.shares


@dataclass(frozen=True)
class StockRead:
    """Pin once before PA. Reuse #89's original readback transaction at each cut."""

    opening: Portfolio
    database: tuple
    batch_relation: tuple

    @classmethod
    def bind(cls, ctx, database, batch_relation):
        _require(type(database) is tuple and len(database) == 13
                 and type(batch_relation) is tuple and len(batch_relation) == 2
                 and all(type(v) is int and v > 0 for v in batch_relation), "STOCK_ORIGIN")
        return cls(_opening(ctx), database, batch_relation)

    def read(self, ctx, reader, tx, ordinal):
        # Relay checks the full REPORT prefix, account state and the other four
        # relations in this same new read-only connection before publishing.
        _require(_opening(ctx) is self.opening, "STOCK_OPENING_CHANGED")
        _require(tx.db is reader and type(ordinal) is int and 0 <= ordinal <= 3
                 and tx.revision == ordinal and recovery._database(reader) == self.database,
                 "STOCK_CUT")
        _require(reader.execute("""
            SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only')
        """).fetchone() == ("repeatable read", "on"), "STOCK_TRANSACTION")
        # Read relation identity and all original batches together. No implicit
        # zero for a missing table, hidden rows, another schema or a replaced heap.
        rows = reader.execute("""
            SELECT c.oid, c.relfilenode, (SELECT count(*) FROM t4_batch)
            FROM pg_catalog.pg_class c WHERE c.oid='t4_batch'::regclass
              AND c.relnamespace=current_schema()::regnamespace AND c.relkind='r'
              AND c.relpersistence='p' AND NOT c.relrowsecurity
        """).fetchall()
        return _shares(self.opening, self.batch_relation, rows)


def _account(ctx, stock):
    boundary = ctx.session.boundary
    _require(type(stock) is StockRead and _opening(ctx) is stock.opening
             and (boundary.environment, boundary.account_id) == SCOPE
             and boundary.permitted is boundary.trusted_source is boundary.scope_matches is True
             and boundary.live_enabled is boundary.allow_options is False, "POSITION_CONTEXT")


class PositionRead:
    """One parent-held reader for four independent snapshots, in order."""

    def __init__(self, stock, option):
        self.stock, self.option = stock, option
        self.next = 0
        self.active = self.started = self.complete = False
        self.nonzero = []

    @classmethod
    def open(cls, db, ctx, stock, *, contracts):
        _account(ctx, stock)
        _require(recovery._database(db) == stock.database, "POSITION_DATABASE")
        position = OptionPosition.open(db, stock.opening, contracts=contracts)
        _require(position.origin[1][3:] == stock.batch_relation, "POSITION_BATCH")
        return cls(stock, position)

    @contextmanager
    def cut(self, ordinal):
        """Enter before connecting. Do not publish until both read contexts exit."""
        if self.nonzero:
            raise AssertionError("FAIL:S23_POSITION", tuple(self.nonzero))
        _require(not self.active and type(ordinal) is int and ordinal == self.next < 4,
                 "POSITION_SEQUENCE")
        self.active, self.started, self.complete = True, False, False
        try:
            yield
            _require(self.complete, "POSITION_INCOMPLETE")
        except BaseException as error:
            self.next = None
            if self.nonzero:
                raise AssertionError("FAIL:S23_POSITION", tuple(self.nonzero)) from error
            if isinstance(error, (OSError, psycopg.Error)):
                raise RuntimeError("BLOCKED:S23_POSITION_UNAVAILABLE") from error
            raise
        finally:
            self.active = False
        if self.nonzero:
            raise AssertionError("FAIL:S23_POSITION", tuple(self.nonzero))
        self.next += 1

    def read(self, ctx, reader, tx):
        _require(self.active and not self.started, "POSITION_SEQUENCE")
        self.started = True
        _account(ctx, self.stock)
        _require(reader.info.backend_pid != self.option.writer_pid, "POSITION_READER")
        _require(recovery._database(reader) == self.stock.database, "POSITION_DATABASE")
        n = self.next
        try:
            contracts = self.option.read(reader, tx, n)
        except RuntimeError as gap:
            # A missing option row does not invalidate an independently bound stock cut.
            try:
                shares = self.stock.read(ctx, reader, tx, n)
            except RuntimeError as other:
                gap.add_note(str(other))
            else:
                if shares:
                    self.nonzero.append((n, "SHARE", shares))
            raise
        if contracts:
            self.nonzero.append((n, "CONTRACT", contracts))
        shares = self.stock.read(ctx, reader, tx, n)
        if shares:
            self.nonzero.append((n, "SHARE", shares))
        self.complete = True
        return shares, contracts


@pytest.mark.parametrize("change", [
    dict(scope=("SIMULATOR", "B")), dict(complete=False), dict(shares=False),
    dict(shares=None), dict(snapshot_id=""), dict(as_of=""),
], ids=["wrong-account", "incomplete", "bool", "missing-shares", "missing-id", "missing-time"])
def test_s23_unproved_opening(ctx, change):
    with pytest.raises(RuntimeError, match="BLOCKED:S23_STOCK_OPENING"):
        _opening(replace(ctx, portfolio=replace(ctx.portfolio, **change)))


def test_s23_assignment_is_not_account_evidence(ctx, qa):
    with pytest.raises(RuntimeError, match="BLOCKED:S23_STOCK_OPENING"):
        _opening(replace(ctx, portfolio=qa["unsupported_assignment"]))


@pytest.mark.parametrize("rows", [
    [], [(42, 51, 0)], [(41, 52, 0)], [(41, 51, None)], [(41, 51, False)],
], ids=["missing", "other-table", "other-heap", "missing-count", "bool-count"])
def test_s23_unproved_batch_read(ctx, rows):
    # Classifier inputs only, no database or observation is created.
    with pytest.raises(RuntimeError, match="BLOCKED:S23_STOCK_BATCH_EVIDENCE"):
        _shares(_opening(ctx), (41, 51), rows)


def test_s23_nonzero_stock_is_not_erased(ctx):
    sample = replace(_opening(ctx), shares=4)
    assert _shares(sample, (41, 51), [(41, 51, 0)]) == 4
    with pytest.raises(AssertionError, match="S23_UNEXPECTED_STOCK_BATCH"):
        _shares(sample, (41, 51), [(41, 51, 1)])
