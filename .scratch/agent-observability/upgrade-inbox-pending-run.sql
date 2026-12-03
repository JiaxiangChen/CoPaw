-- Apply once to an existing observability database before enabling pending status.
-- Invalid JSON and nonterminal events remain NULL. This does not change ingestion.
ALTER TABLE swe_agentobs_inbox
    ADD COLUMN pending_run_id VARCHAR(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin
        GENERATED ALWAYS AS (CASE WHEN JSON_VALID(payload_text) THEN
            CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(payload_text, '$.event_name')) = 'run.ended'
                AND JSON_TYPE(JSON_EXTRACT(payload_text, '$.obs_run_id')) = 'STRING'
                THEN LEFT(JSON_UNQUOTE(JSON_EXTRACT(payload_text, '$.obs_run_id')), 36)
                ELSE NULL END
            ELSE NULL END) STORED,
    ADD KEY ix_agentobs_inbox_pending_run (processing_state, pending_run_id);
