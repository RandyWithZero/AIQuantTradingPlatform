BEGIN;
CREATE SCHEMA data01;

-- One immutable T1 row holds both the business identity and its notification.
-- This schema is private to one synthetic instance (ADR 0001).
CREATE TABLE data01.intake (
    environment text NOT NULL CHECK (environment = 'SIMULATOR'),
    account_id text NOT NULL CHECK (account_id = 'A'),
    intent jsonb NOT NULL,
    decision jsonb NOT NULL,
    issuance jsonb,
    issuance_hash text,
    intent_id uuid GENERATED ALWAYS AS ((intent #>> '{payload,intent_id}')::uuid) STORED,
    idempotency_key text GENERATED ALWAYS AS (intent #>> '{payload,idempotency_key}') STORED NOT NULL,
    intent_event_id uuid GENERATED ALWAYS AS ((intent ->> 'event_id')::uuid) STORED NOT NULL,
    decision_event_id uuid GENERATED ALWAYS AS ((decision ->> 'event_id')::uuid) STORED NOT NULL,
    decision_id uuid GENERATED ALWAYS AS ((decision #>> '{payload,decision_id}')::uuid) STORED NOT NULL,
    authorization_id uuid GENERATED ALWAYS AS ((decision #>> '{payload,authorization_id}')::uuid) STORED,
    reservation_id uuid GENERATED ALWAYS AS ((decision #>> '{payload,reservation_id}')::uuid) STORED,
    PRIMARY KEY (environment, account_id, intent_id),
    UNIQUE (environment, account_id, idempotency_key),
    UNIQUE (environment, account_id, decision_id),
    UNIQUE (environment, account_id, authorization_id),
    UNIQUE (environment, account_id, intent_id, authorization_id),
    UNIQUE (environment, account_id, reservation_id),
    CHECK ((
        intent ->> 'environment' = environment AND decision ->> 'environment' = environment
        AND intent ->> 'account_id' = account_id AND decision ->> 'account_id' = account_id
        AND intent ->> 'event_type' = 'OrderIntent' AND decision ->> 'event_type' = 'RiskDecision'
        AND intent ->> 'schema_version' = '1.0.0' AND decision ->> 'schema_version' = '1.0.0'
        AND decision ->> 'causation_id' = intent_event_id::text
        AND decision #>> '{payload,intent_id}' = intent_id::text
        AND decision #>> '{payload,intent_hash}' = intent #>> '{payload,intent_hash}'
        AND intent_event_id <> decision_event_id
    ) IS TRUE),
    CHECK ((
        CASE decision #> '{payload,allowed}'
            WHEN 'true'::jsonb THEN
                authorization_id IS NOT NULL AND reservation_id IS NOT NULL
                AND jsonb_typeof(issuance) = 'object' AND issuance_hash ~ '^[a-f0-9]{64}$'
                AND issuance ->> 'authorization_id' = authorization_id::text
                AND issuance ->> 'decision_event_id' = decision_event_id::text
                AND issuance ->> 'reservation_id' = reservation_id::text
            WHEN 'false'::jsonb THEN
                authorization_id IS NULL AND reservation_id IS NULL
                AND issuance IS NULL AND issuance_hash IS NULL
            ELSE false
        END
    ) IS TRUE)
);

-- The same E cannot switch roles between two otherwise distinct submissions.
CREATE TABLE data01.event_key (
    environment text NOT NULL,
    account_id text NOT NULL,
    event_id uuid NOT NULL,
    intent_id uuid NOT NULL,
    PRIMARY KEY (environment, account_id, event_id),
    FOREIGN KEY (environment, account_id, intent_id)
        REFERENCES data01.intake (environment, account_id, intent_id)
);
CREATE FUNCTION data01.bind_events() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO data01.event_key VALUES
        (NEW.environment, NEW.account_id, NEW.intent_event_id, NEW.intent_id),
        (NEW.environment, NEW.account_id, NEW.decision_event_id, NEW.intent_id);
    RETURN NEW;
END;
$$;
CREATE TRIGGER bind_events AFTER INSERT ON data01.intake
    FOR EACH ROW EXECUTE FUNCTION data01.bind_events();

-- No separate insert can be forgotten. Denials never appear here.
CREATE VIEW data01.outbox AS
    SELECT environment, account_id, intent_id, intent_id AS client_order_ref,
           decision_event_id, authorization_id, reservation_id, issuance_hash
    FROM data01.intake WHERE authorization_id IS NOT NULL;

-- Durable local delivery receipt. A receipt is neither an attempt nor a fill.
CREATE TABLE data01.delivery (
    environment text NOT NULL,
    account_id text NOT NULL,
    intent_id uuid NOT NULL,
    authorization_id uuid NOT NULL,
    PRIMARY KEY (environment, account_id, intent_id),
    FOREIGN KEY (environment, account_id, intent_id, authorization_id)
        REFERENCES data01.intake (environment, account_id, intent_id, authorization_id)
);

-- Each receipt is also the durable inbox reference. Recovery can read the
-- original handoff even after the notification has disappeared from pending.
-- This historical view never implies that an order is still READY.
CREATE VIEW data01.inbox AS
    SELECT d.environment, d.account_id, d.intent_id, d.authorization_id,
           i.intent, i.decision, i.issuance, i.issuance_hash
    FROM data01.delivery d JOIN data01.intake i
        USING (environment, account_id, intent_id, authorization_id);

CREATE TABLE data01.quote (
    environment text NOT NULL CHECK (environment = 'SIMULATOR'),
    account_id text NOT NULL CHECK (account_id = 'A'),
    instrument_id text NOT NULL CHECK (instrument_id IN ('SYNTH', 'HK_SYNTH')),
    snapshot_id text NOT NULL CHECK (snapshot_id <> ''),
    as_of timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    available_at timestamptz NOT NULL,
    calendar_version text NOT NULL,
    adjustment_version text NOT NULL,
    license text NOT NULL CHECK (license = 'SYNTHETIC_ONLY'),
    delayed boolean NOT NULL,
    bid_cents bigint,
    ask_cents bigint,
    PRIMARY KEY (environment, account_id, instrument_id, snapshot_id),
    CHECK (as_of <= received_at AND received_at <= available_at),
    CHECK (date_trunc('milliseconds', as_of) = as_of
        AND date_trunc('milliseconds', received_at) = received_at
        AND date_trunc('milliseconds', available_at) = available_at)
);
CREATE INDEX quote_history ON data01.quote
    (environment, account_id, instrument_id, as_of DESC, available_at DESC);

CREATE FUNCTION data01.reject_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'immutable simulator history';
END;
$$;

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON data01.intake
    FOR EACH STATEMENT EXECUTE FUNCTION data01.reject_change();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON data01.event_key
    FOR EACH STATEMENT EXECUTE FUNCTION data01.reject_change();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON data01.delivery
    FOR EACH STATEMENT EXECUTE FUNCTION data01.reject_change();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON data01.quote
    FOR EACH STATEMENT EXECUTE FUNCTION data01.reject_change();
COMMIT;
