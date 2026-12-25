-- Problems now have a date, because every stored day is checked, and only prices from sound days may be used.
-- The next download checks the whole history again, so issues without a date are closed here.
ALTER TABLE data_issues ADD COLUMN date TEXT;
UPDATE data_issues SET resolved_at = CURRENT_TIMESTAMP WHERE resolved_at IS NULL;
CREATE INDEX open_data_issues ON data_issues (check_name, instrument_id) WHERE resolved_at IS NULL;

ALTER TABLE data_runs ADD COLUMN error_type TEXT;
