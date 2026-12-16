"""Synthetic transaction witnesses, independent of the ledger and OMS implementations."""

from backend.data.outbox import SCOPE, receive

DDL = """
CREATE SCHEMA probe;
CREATE TABLE probe.before_insert (writer int PRIMARY KEY);
CREATE TABLE probe.cash (
    environment text, account_id text, available int NOT NULL CHECK (available >= 0),
    PRIMARY KEY (environment, account_id)
);
INSERT INTO probe.cash VALUES ('SIMULATOR', 'A', 10000);
CREATE TABLE probe.reservation (intent_id uuid PRIMARY KEY, cents int NOT NULL);
CREATE TABLE probe.audit (intent_id uuid PRIMARY KEY, ok boolean NOT NULL CHECK (ok));
CREATE TABLE probe.todo (
    environment text, account_id text, intent_id uuid, authorization_id uuid NOT NULL,
    PRIMARY KEY (environment, account_id, intent_id),
    FOREIGN KEY (environment, account_id, intent_id) REFERENCES data01.delivery
);
"""


def lock_cash(conn):
    return conn.execute("""
        SELECT available FROM probe.cash WHERE environment=%s AND account_id=%s FOR UPDATE
    """, SCOPE).fetchone()[0]


def deliver(conn, iid):
    message = receive(conn, SCOPE, iid)
    if message is None:
        return False
    conn.execute("INSERT INTO probe.todo VALUES (%s, %s, %s, %s)",
                 (*SCOPE, iid, message[2]["authorization_id"]))
    return True


def delivery_counts(conn, iid):
    return conn.execute("""
        SELECT (SELECT count(*) FROM data01.delivery WHERE intent_id=%s),
               (SELECT count(*) FROM data01.inbox WHERE intent_id=%s),
               (SELECT count(*) FROM probe.todo WHERE intent_id=%s)
    """, (iid, iid, iid)).fetchone()
