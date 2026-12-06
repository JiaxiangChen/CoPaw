-- Pause inbox writers and projectors before applying in the application database (SWE_DB_NAME).
-- If the previous generated column and index exist, replace this ALTER with:
-- ALTER TABLE swe_agentobs_inbox MODIFY COLUMN pending_run_id
--     VARCHAR(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL;
-- If the regular column or index already exists, add only the missing object.
ALTER TABLE swe_agentobs_inbox
    ADD COLUMN pending_run_id VARCHAR(36) CHARACTER SET utf8mb4 COLLATE utf8mb4_bin NULL,
    ADD KEY ix_agentobs_inbox_pending_run (processing_state, pending_run_id);

-- If previously installed, have the DBA remove the legacy triggers
-- swe_agentobs_inbox_pending_run_insert and swe_agentobs_inbox_pending_run_update.
-- For a large inbox, add bounded ingest_id ranges.
UPDATE swe_agentobs_inbox
SET pending_run_id = CASE
    WHEN processing_state = 0 AND JSON_VALID(payload_text) THEN
        CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(payload_text, '$.event_name')) = 'run.ended'
            AND JSON_TYPE(JSON_EXTRACT(payload_text, '$.obs_run_id')) = 'STRING'
            THEN LEFT(JSON_UNQUOTE(JSON_EXTRACT(payload_text, '$.obs_run_id')), 36)
            ELSE NULL
        END
    ELSE NULL
END
WHERE (processing_state = 0 AND payload_text IS NOT NULL)
   OR pending_run_id IS NOT NULL;
