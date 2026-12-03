INSERT INTO swe_agentobs_inbox (payload_text, pending_run_id)
SELECT incoming.payload_text,
    CASE WHEN JSON_VALID(incoming.payload_text) THEN
        CASE WHEN JSON_UNQUOTE(JSON_EXTRACT(incoming.payload_text, '$.event_name')) = 'run.ended'
            AND JSON_TYPE(JSON_EXTRACT(incoming.payload_text, '$.obs_run_id')) = 'STRING'
            THEN LEFT(JSON_UNQUOTE(JSON_EXTRACT(incoming.payload_text, '$.obs_run_id')), 36)
            ELSE NULL
        END
        ELSE NULL
    END
FROM (SELECT %s AS payload_text) AS incoming;
