-- Apply once to an existing mysql-metadata schema.
ALTER TABLE swe_conversation_chats
    ADD KEY ix_conv_chat_obs_source
        (service_unit_key, source_key, deleted_at, updated_at, id),
    ADD KEY ix_conv_chat_obs_session
        (service_unit_key, source_key, external_session_key, deleted_at, updated_at, id);
