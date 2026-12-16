BEGIN;
LOCK TABLE data01.intake, data01.delivery, data01.quote IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM data01.intake) OR EXISTS (SELECT FROM data01.delivery)
       OR EXISTS (SELECT FROM data01.quote) THEN
        RAISE EXCEPTION 'history present: freeze and retain this database';
    END IF;
END;
$$;
DROP VIEW data01.outbox;
DROP VIEW data01.inbox;
DROP TABLE data01.delivery;
DROP TABLE data01.event_key;
DROP TABLE data01.intake;
DROP FUNCTION data01.bind_events();
DROP TABLE data01.quote;
DROP FUNCTION data01.reject_change();
DROP SCHEMA data01;
COMMIT;
