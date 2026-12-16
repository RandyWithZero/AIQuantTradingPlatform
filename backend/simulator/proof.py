"""Source-side H7 v2. Each read commits its barrier at the end of its cut."""

from copy import deepcopy
from dataclasses import dataclass

from backend.core.contracts import amount, cents, digest
from .evidence import DOMAIN, GENERATION, integer, require

QUERY = "whole-account-from-genesis"


def record(position, kind, identity, content):
    return dict(position=position, kind=kind, identity=identity, content=content)


def contiguous(records):
    for expected, row in enumerate(records, 1):
        if not integer(row["position"], 1) or row["position"] != expected:
            return expected - 1
    return len(records)


@dataclass(frozen=True)
class Snapshot:
    manifest: dict
    pages: list
    records: list

    @property
    def watermark(self):
        return contiguous(self.records)


def project(records, quantity):
    """Replay only committed economic records. Never use the caller's balances."""
    outcomes, orders, fills = [], [], []
    cash, shares = 100_000, 0
    for row in records:
        pos, data = row["position"], row["content"]
        if row["kind"] == "OUTCOME":
            outcomes.append(dict(position=pos, **data))
            if data["state"] == "ACCEPTED":
                orders.append(dict(ref=row["identity"], order="O1", status="OPEN", status_at=None))
        elif row["kind"] == "MATCH":
            fills.append(data)
            economics = data["economics"]
            qty = int(economics["qty_delta"])
            cash -= qty * cents(economics["price"])
            shares += qty
        elif row["kind"] == "STATUS":
            orders[0].update(status=data["status"], status_at=pos)
    if orders:
        orders[0].update(cumulative=shares, leaves=quantity - shares)
    return dict(outcomes=outcomes, orders=orders, fills=fills, corrections=[],
                positions=[["SYNTH", shares]], balances=[["USD", amount(cash)]],
                unsettled=[["USD", "0.00"]])


def packet(records, quantity):
    """One row per page, including an explicit terminal page for each empty stream."""
    w = contiguous(records)
    require(w == len(records) and records[-1]["kind"] == "BARRIER")
    streams = project(records, quantity)
    context = dict(version=2, scope=DOMAIN, generation=GENERATION, query=QUERY,
                   snapshot=f"snap-{w}", revision=records[-1]["content"]["revision"],
                   barrier=w, watermark=w, prefix=digest(records),
                   applied={stream: (GENERATION, w) for stream in streams})
    counts, pages = {}, []
    for name, rows in streams.items():
        size = max(1, len(rows))
        counts[name] = (size, len(rows))
        for i in range(size):
            pages.append(dict(context, stream=name, index=i, rows=rows[i:i + 1],
                              next=i + 1 if i + 1 < size else None))
    manifest = dict(context, counts=counts, hashes=[digest(page) for page in pages])
    return Snapshot(manifest, pages, list(records))


def transmit(original, *, omit_page, omit_position):
    result = deepcopy(original)
    if omit_page is not None:
        require(integer(omit_page) and omit_page < len(result.pages), "INVALID_PAGE")
        result.pages.pop(omit_page)
    if omit_position is not None:
        require(integer(omit_position, 1) and omit_position <= len(result.records), "INVALID_POSITION")
        result.records.pop(omit_position - 1)
    return result
