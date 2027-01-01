-- Corrections after the second code review of the Trader. See docs/agents-design.md, sections 3.5 and 6.3.

-- NULL: not known, because the run has not ended or was cut off. Before, that was saved as 0.
ALTER TABLE agent_runs RENAME COLUMN input_tokens  TO old_input_tokens;
ALTER TABLE agent_runs RENAME COLUMN cached_tokens TO old_cached_tokens;
ALTER TABLE agent_runs RENAME COLUMN output_tokens TO old_output_tokens;
ALTER TABLE agent_runs RENAME COLUMN searches      TO old_searches;
ALTER TABLE agent_runs ADD COLUMN input_tokens  INTEGER CHECK (input_tokens >= 0);
ALTER TABLE agent_runs ADD COLUMN cached_tokens INTEGER CHECK (cached_tokens >= 0);
ALTER TABLE agent_runs ADD COLUMN output_tokens INTEGER CHECK (output_tokens >= 0);
ALTER TABLE agent_runs ADD COLUMN searches      INTEGER CHECK (searches >= 0);
UPDATE agent_runs
SET input_tokens = old_input_tokens, cached_tokens = old_cached_tokens, output_tokens = old_output_tokens, searches = old_searches
WHERE status != 'running' AND COALESCE(error, '') NOT IN ('It ended without a result', 'The program was stopped');
ALTER TABLE agent_runs DROP COLUMN old_input_tokens;
ALTER TABLE agent_runs DROP COLUMN old_cached_tokens;
ALTER TABLE agent_runs DROP COLUMN old_output_tokens;
ALTER TABLE agent_runs DROP COLUMN old_searches;

-- What supports a skip or a hold: a statement, a link, and the exact words of that page.
-- NULL: the advice follows the signal, or the reason is the service's own figure.
ALTER TABLE trader_reviews ADD COLUMN proof TEXT;
