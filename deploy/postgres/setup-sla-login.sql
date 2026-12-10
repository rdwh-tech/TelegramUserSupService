\set ON_ERROR_STOP on
DO $setup$
BEGIN
    RAISE EXCEPTION 'SLA login setup is not implemented';
END
$setup$;
