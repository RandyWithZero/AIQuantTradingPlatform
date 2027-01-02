"""ADR 0007. Verify loopback response bytes independently of the server."""
import json
from contextlib import closing
from hashlib import sha256
from http.client import HTTPConnection
from secrets import token_hex

import pytest

from test_binding_http import URL, select, unchanged
from test_broker_binding import checked
from test_http import HOST, ORIGIN, PORT, service


def encode(command):
    return json.dumps(command, separators=(",", ":")).encode()


def matches(nonce, request, body, proof):
    method = "POST" if request else "GET"
    prefix = f"binding-v1\0{nonce}\0{method}\0/api/broker-binding\0".encode("ascii")
    return proof == sha256(prefix + request + b"\0" + body).hexdigest()


def wire(request, *ids, expected=200):
    with closing(HTTPConnection(HOST, PORT, timeout=5)) as conn:
        conn.putrequest("POST" if request else "GET", URL)
        conn.putheader("Origin", ORIGIN)
        for i, nonce in enumerate(ids):
            conn.putheader("X-Binding-Request" if i == 0 else "x-binding-request", nonce)
        if request:
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(len(request)))
        conn.endheaders(request)
        response = conn.getresponse()
        body = response.read()
        assert response.status == expected and response.getheader("Cache-Control") == "no-store"
        assert response.getheader("X-State-Proof") is None
        proof = response.getheader("X-Binding-Proof")
        if ids and expected == 200:
            assert matches(ids[0], request, body, proof)
        else:
            assert proof is None
        return body, proof


def send(command):
    return json.loads(wire(encode(command), token_hex(16))[0])


@pytest.mark.parametrize("source,option", [("IBKR", "IBKR-DEMO-2"), ("TIGER", "TIGER-DEMO-1")])
def test_same_account_replay(tmp_path, source, option):
    db = tmp_path / "desk.db"
    file = tmp_path / "desk.db.binding.json"
    flows = set()

    def choose():
        start = checked(send(dict(action="authorize", source=source)), "CHOOSING")
        assert option in {item["option_id"] for item in start["choices"]}
        select_cmd = dict(action="select", source=source, flow_id=start["flow_id"], option_id=option)
        selected = checked(send(select_cmd), "CONFIRMING")
        assert selected["option_id"] == option
        flows.update((start["flow_id"], selected["flow_id"]))
        return encode(dict(select_cmd, action="confirm", flow_id=selected["flow_id"]))

    with service(db, "new"), unchanged(db):
        empty, _ = wire(b"", token_hex(16))
        checked(json.loads(empty), "UNBOUND")
        first = choose()
        nonce = token_hex(16)
        saved, receipt = wire(first, nonce)
        bound = checked(json.loads(saved), "SIMULATED")
        assert bound["saved"] is True and bound["option_id"] == option
        record = dict(version=1, source=source, option_id=option)
        assert json.loads(file.read_bytes()) == record
        old_read = wire(b"", token_hex(16))
        assert old_read[0] == saved
        unlink = dict(action="unlink", source=source, binding_id=bound["binding_id"])
        assert send(unlink) == json.loads(empty) and not file.exists()

        # Substitute the first 200 locally. Neither challenge is forwarded.
        second = choose()
        assert len(flows) == 4
        pending = token_hex(16)
        assert not matches(pending, second, saved, None)
        assert not matches(pending, second, saved, receipt)
        verify = token_hex(16)
        assert not matches(verify, b"", old_read[0], None)
        assert not matches(verify, b"", *old_read)
        assert not file.exists()

        # Vary just the request number, flow, encoding, method/body or response.
        assert not matches(pending, first, saved, receipt)
        assert not matches(nonce, second, saved, receipt)
        assert not matches(nonce, first + b" ", saved, receipt)
        assert not matches(nonce, b"", saved, receipt)
        assert not matches(nonce, first, saved + b" ", receipt)
        read_id = token_hex(16)
        current, proof = wire(b"", read_id)
        assert not matches(read_id, b"", *old_read)
        assert not matches(read_id, b"", old_read[0], proof)
        assert checked(json.loads(current), "CONFIRMING")["saved"] is False
        assert not file.exists()

        # A separate explicit confirmation. Identical fresh reads must verify.
        again, _ = wire(second, token_hex(16))
        new = checked(json.loads(again), "SIMULATED")
        assert new == dict(bound, binding_id=new["binding_id"])
        assert new["binding_id"] != bound["binding_id"] and json.loads(file.read_bytes()) == record
        previous = wire(b"", token_hex(16))
        fresh = token_hex(16)
        latest = wire(b"", fresh)
        assert previous[0] == latest[0] == again and not matches(fresh, b"", *previous)
        assert send(dict(unlink, binding_id=new["binding_id"])) == json.loads(empty)
        after = token_hex(16)
        assert wire(b"", after)[0] == empty and not file.exists()
        assert not matches(after, b"", *latest)


def test_invalid_request_headers_precede_consumption_and_storage(tmp_path):
    db = tmp_path / "desk.db"
    file = tmp_path / "desk.db.binding.json"
    valid = token_hex(16)
    invalid = [("",), ("a" * 31,), ("a" * 33,), ("A" * 32,), ("g" * 32,),
               (valid, valid), (valid, token_hex(16)), (valid + "," + valid,)]
    with service(db, "new"), unchanged(db):
        confirm = encode(select(send, "IBKR"))
        for ids in invalid:
            assert wire(b"", *ids, expected=400)[0] == b"{}"
            assert wire(confirm, *ids, expected=400)[0] == b"{}"
            assert not file.exists()
        bound = checked(json.loads(wire(confirm, token_hex(16))[0]), "SIMULATED")
        assert json.loads(wire(confirm, token_hex(16), expected=409)[0]) == {"error": "STALE_FLOW"}
        unlink = encode(dict(action="unlink", source="IBKR", binding_id=bound["binding_id"]))
        saved = file.read_bytes()
        for ids in invalid:
            assert wire(unlink, *ids, expected=400)[0] == b"{}"
            assert file.read_bytes() == saved
        checked(json.loads(wire(unlink, token_hex(16))[0]), "UNBOUND")
        assert not file.exists()
        file.write_bytes(b"{}")
        assert json.loads(wire(b"", token_hex(16), expected=503)[0]) == {"error": "BINDING_UNCONFIRMED"}


def test_legacy_and_cancel(tmp_path):
    db = tmp_path / "desk.db"
    with service(db, "new"), unchanged(db):
        empty, _ = wire(b"")
        assert wire(b"", token_hex(16))[0] == empty
        legacy, _ = wire(encode(dict(action="authorize", source="TIGER")))
        assert wire(b"", token_hex(16))[0] == legacy
        flow = checked(json.loads(legacy), "CHOOSING")["flow_id"]
        assert send(dict(action="cancel", source="TIGER", flow_id=flow)) == json.loads(empty)
