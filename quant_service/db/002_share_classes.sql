-- shares_outstanding now counts every share class. Older rows need a complete download again,
-- which happens when no earlier download is on record.
UPDATE data_runs SET rows_saved = 0;
