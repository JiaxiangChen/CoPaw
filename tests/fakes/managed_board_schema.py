# -*- coding: utf-8 -*-
"""新批看板的SQLite测试结构，不属于应用启动DDL。"""

import json


def add_board_tables(connection):
    connection.create_function(
        "CONCAT",
        -1,
        lambda *parts: (
            None
            if any(part is None for part in parts)
            else "".join(map(str, parts))
        ),
    )
    connection.create_function(
        "JSON_LENGTH",
        1,
        lambda value: len(json.loads(value)),
    )
    connection.executescript("""
        CREATE TABLE swe_cron_managed_trigger_receipts (
            origin TEXT NOT NULL DEFAULT 'cron',
            batch_paused INTEGER NOT NULL DEFAULT 0,
            receipt_id TEXT PRIMARY KEY, callback_key TEXT UNIQUE,
            tenant_id TEXT, source_id TEXT, agent_id TEXT, job_id TEXT,
            external_job_id TEXT, operation_id TEXT, kind TEXT,
            trigger_id TEXT, logical_fire_at TEXT, physical_fire_at TEXT,
            batch_id TEXT, status TEXT, response_json TEXT, members_json TEXT,
            created_at TEXT
        );
        CREATE TABLE swe_cron_temp_queue_control (
            source_id TEXT PRIMARY KEY, paused INTEGER NOT NULL DEFAULT 0,
            generation INTEGER NOT NULL DEFAULT 0, cleared_by TEXT, cleared_at TEXT
        );
        INSERT INTO swe_cron_temp_queue_control (source_id) VALUES ('');
        CREATE TABLE swe_cron_temp_queue_requests (
            request_pk TEXT PRIMARY KEY, request_id TEXT, request_scope TEXT,
            request_hash TEXT, entry_point TEXT, actor_id TEXT, remote_ip TEXT,
            accepted_generation INTEGER, accepted_at TEXT, item_count INTEGER,
            next_item_index INTEGER DEFAULT 0, status TEXT, lease_owner TEXT DEFAULT '', lease_until TEXT
        );
        CREATE TABLE swe_cron_temp_queue_request_items (
            request_pk TEXT, item_index INTEGER, tenant_id TEXT, source_id TEXT,
            agent_id TEXT, job_id TEXT, outcome TEXT DEFAULT 'pending', reason TEXT,
            batch_id TEXT, execution_id TEXT, execution_status TEXT, attempt INTEGER,
            processed_at TEXT, PRIMARY KEY (request_pk,item_index)
        );
        CREATE TABLE swe_cron_managed_batch_members (
            batch_id TEXT NOT NULL, member_id TEXT NOT NULL,
            tenant_id TEXT NOT NULL, source_id TEXT NOT NULL,
            agent_id TEXT NOT NULL, job_id TEXT NOT NULL,
            initial_execution_id TEXT NOT NULL, current_execution_id TEXT NOT NULL,
            business_attempt INTEGER NOT NULL, member_role TEXT NOT NULL,
            dispatch_order INTEGER NOT NULL, version INTEGER NOT NULL,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY (batch_id, member_id),
            UNIQUE (batch_id, tenant_id, source_id, agent_id, job_id)
        );
        CREATE TABLE swe_cron_batch_dependencies (
            batch_id TEXT PRIMARY KEY, tenant_id TEXT, source_id TEXT,
            parent_job_id TEXT, status TEXT, snapshot_json TEXT,
            ready_at TEXT, next_check_at TEXT, deadline_at TEXT,
            last_reason TEXT, version INTEGER, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE swe_cron_dependencies (
            dependency_id TEXT PRIMARY KEY, tenant_id TEXT, source_id TEXT,
            name TEXT, method TEXT, url TEXT, headers_json TEXT, query_json TEXT,
            body_json TEXT, success_json TEXT, timeout_ms INTEGER, enabled INTEGER,
            version INTEGER
        );
        CREATE TABLE swe_cron_managed_dispatch_events (
            event_order INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id TEXT NOT NULL UNIQUE, event_key TEXT NOT NULL UNIQUE,
            tenant_id TEXT NOT NULL, source_id TEXT NOT NULL,
            agent_id TEXT NOT NULL, job_id TEXT NOT NULL,
            execution_id TEXT, batch_id TEXT, member_id TEXT,
            event_type TEXT NOT NULL, execution_version INTEGER,
            actor_id TEXT NOT NULL, occurred_at TEXT NOT NULL,
            details_json TEXT NOT NULL
        );
    """)
