-- Apply once to the independent Agent observability database before deployment.
ALTER TABLE swe_agentobs_runs
    ADD COLUMN diagnostic_flags INT UNSIGNED DEFAULT NULL,
    ADD INDEX ix_agentobs_runs_diagnostic_flags (diagnostic_flags, run_id);
