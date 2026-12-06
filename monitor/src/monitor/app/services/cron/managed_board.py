# -*- coding: utf-8 -*-
"""新看板按来源只读共库；概览在完整过滤范围聚合，不以当前页代替总量。"""

import json

from . import managed_board_sql as sql
from ...models.managed_board import BoardDetailQuery

ACCEPTED_DISPATCH_RETRY_EXHAUSTED = "cron_accepted_dispatch_retry_exhausted"
ACCEPTED_DISPATCH_FAILURE_MESSAGE = "派发失败，请检查技能配置"
WORKER_CLEARED = "cron_worker_cleared"
WORKER_CLEARED_MESSAGE = "worker清理"


class ManagedBoardUnavailable(RuntimeError):
    """关系或表不可用时不能返回假空数据。"""


def batch_item(row):
    if row["status"] == "unavailable":
        raise ManagedBoardUnavailable("cron_batch_relation_incomplete")
    fields = (
        "batch_id",
        "tenant_id",
        "source_id",
        "agent_id",
        "job_id",
        "job_name",
        "member_count",
        "done_count",
        "failed_count",
        "success_count",
        "skipped_count",
        "provider_id",
        "model_id",
        "active_count",
        "waiting_count",
        "status",
        "dependency_status",
    )
    result = {name: row[name] for name in fields}
    result["dependency_ready_at"] = sql.time_text(
        row.get("dependency_ready_at"),
    )
    result["dependency_next_check_at"] = sql.time_text(
        row.get("dependency_next_check_at"),
    )
    result["dispatch_paused"] = bool(row["dispatch_paused"])
    result["batch_paused"] = bool(row["batch_paused"])
    result["batch_follow_level"] = row.get("batch_follow_level")
    result["origin"] = row.get("origin", "cron")
    result["cancelable"] = bool(row.get("cancelable"))
    result["batch_worker_ratio"] = row.get("batch_worker_ratio")
    result["batch_worker_ratio_editable"] = bool(
        row.get("batch_worker_ratio_editable"),
    )
    # 新协议没有批次级Owner；dispatch_owner是派发令牌，不能暴露。
    result["lock_owner"] = None
    result.update(
        {
            name: sql.time_text(row[name])
            for name in (
                "logical_fire_at",
                "physical_fire_at",
                "created_at",
                "finished_at",
            )
        },
    )
    result["completion_rate"] = (
        row["done_count"] / row["member_count"]
        if row["member_count"]
        else None
    )
    return result


def member_item(row):
    spec = json.loads(row["spec_json"])
    meta = json.loads(row["dispatch_meta_json"])
    initial_meta = json.loads(row["initial_dispatch_meta_json"] or "{}")
    names = (
        *sql.KEYS,
        "member_id",
        "execution_id",
        "business_attempt",
        "member_role",
        "member_order",
        "status",
        "settled_status",
        "settled_error_code",
        "provider_id",
        "model_id",
        "definition_version",
        "current_definition_version",
        "dispatch_attempt",
        "management_status",
        "dispatch_state",
        "error_code",
        "actor_id",
        "history_execution_id",
    )
    result = {name: row.get(name) for name in names}
    result.update(
        {
            name: sql.time_text(row.get(name))
            for name in (
                "not_before_at",
                "accepted_at",
                "started_at",
                "finished_at",
                "settled_at",
            )
        },
    )
    result.update(
        {
            "job_name": spec.get("name"),
            "bbk_id": spec.get("bbk_id"),
            "dispatch_priority": meta.get("dispatch_priority"),
            "viewer_heat_score": initial_meta.get("viewer_heat_score"),
            "error_message": member_error_message(row),
            "error_type": row.get("history_error_type"),
        },
    )
    return result


def member_error_message(row):
    code = row.get("settled_error_code") or row.get("error_code")
    if code == WORKER_CLEARED:
        return WORKER_CLEARED_MESSAGE
    if row.get("error_code") == ACCEPTED_DISPATCH_RETRY_EXHAUSTED:
        return ACCEPTED_DISPATCH_FAILURE_MESSAGE
    if code == "cron_async_subtasks_failed":
        code = "子任务执行失败"
    if (
        row.get("status") not in {"error", "dispatch_failed"}
        and row.get(
            "settled_status",
        )
        != "error"
    ):
        return ""
    try:
        meta = json.loads(row.get("result_json") or "{}")
    except (ValueError, TypeError):
        meta = {}
    detail = meta.get("error_detail") if isinstance(meta, dict) else None
    # 只返回现有摘要字段，不展开整个结果或异常链。
    for value in (row.get("history_error_message"), detail, code):
        if isinstance(value, str) and value.strip():
            return value[:2048]
    return ""


class ManagedBoardQuery:
    async def member_attempts(self, source, batch_id, member_id):
        from .managed_board_attempts import member_attempts

        return await member_attempts(self.db, source, batch_id, member_id)

    def __init__(self, db):
        self.db = db

    async def _ready(self):
        await self.db.fetch_all(
            "SELECT batch_worker_ratio FROM swe_cron_job_states LIMIT 0",
        )
        await self.db.fetch_all(f"SELECT origin FROM {sql.RECEIPTS} LIMIT 0")
        await self.db.fetch_all(
            f"SELECT temp_queue_generation FROM {sql.RUNS} LIMIT 0",
        )
        await self.db.fetch_all(
            f"SELECT event_id,event_key,event_order,details_json FROM {sql.EVENTS} LIMIT 0",
        )
        await self.db.fetch_all(
            f"SELECT member_id,current_execution_id,business_attempt FROM {sql.MEMBERS} LIMIT 0",
        )

    async def failure_summary(
        self,
        source,
        *,
        start=None,
        end=None,
        status=None,
        query=None,
        child_status=None,
        has_members=None,
        dependency_status=None,
        follow_min=None,
        follow_max=None,
    ):
        from .managed_board_failures import failure_summary

        await self._ready()
        return await failure_summary(
            self.db,
            source,
            start,
            end,
            status,
            query,
            child_status=child_status,
            has_members=has_members,
            dependency_status=dependency_status,
            follow_min=follow_min,
            follow_max=follow_max,
        )

    async def batches(
        self,
        source,
        *,
        start=None,
        end=None,
        status=None,
        query=None,
        page=1,
        page_size=20,
        child_status=None,
        has_members=None,
        follow_min=None,
        follow_max=None,
        dependency_status=None,
        temporary=False,
    ):
        await self._ready()
        where, params = sql.batch_where(
            source,
            start,
            end,
            query,
            child_status=child_status,
            follow_min=follow_min,
            follow_max=follow_max,
        )
        bound = (*params, status, status) if status else params
        rows = await self.db.fetch_all(
            sql.list_query(
                where,
                bool(status),
                has_members,
                temporary=temporary,
                dependency_status=dependency_status,
            ),
            (*bound, page_size, (page - 1) * page_size),
        )
        # 全局统计左联分页；即使当前页为空，仍返回一行统计。
        stats = rows[0]
        if stats["unavailable_batches"]:
            raise ManagedBoardUnavailable("cron_batch_relation_incomplete")
        return {
            "items": [
                batch_item(row) for row in rows if row["batch_id"] is not None
            ],
            "total": int(stats.get("page_total", stats["total_batches"])),
            "stats": {
                name: int(stats[name] or 0) for name in sql.STATS_FIELDS
            },
            "page": page,
            "page_size": page_size,
        }

    async def dependency_checks(
        self,
        source,
        batch_id,
        *,
        page=1,
        page_size=20,
    ):
        """批次依赖明细：每次检查、每条依赖一行，供详情页分页查看。"""
        await self._ready()
        table = "swe_cron_dependency_checks"
        total_row = await self.db.fetch_one(
            f"SELECT COUNT(*) AS total FROM {table} "
            "WHERE batch_id=%s AND source_id COLLATE utf8mb4_bin=%s",
            (batch_id, source),
        )
        rows = await self.db.fetch_all(
            "SELECT check_id,dependency_id,checked_at,ready,http_status,"
            "latency_ms,reason,response_digest "
            f"FROM {table} WHERE batch_id=%s AND source_id COLLATE utf8mb4_bin=%s "
            "ORDER BY check_id DESC LIMIT %s OFFSET %s",
            (batch_id, source, page_size, (page - 1) * page_size),
        )
        return {
            "items": [
                {
                    "check_id": row["check_id"],
                    "dependency_id": row["dependency_id"],
                    "checked_at": sql.time_text(row["checked_at"]),
                    "ready": bool(row["ready"]),
                    "http_status": row["http_status"],
                    "latency_ms": row["latency_ms"],
                    "reason": row["reason"],
                    "response_digest": row["response_digest"],
                }
                for row in rows
            ],
            "total": int((total_row or {}).get("total") or 0),
            "page": page,
            "page_size": page_size,
        }

    async def detail(
        self,
        source,
        batch_id,
        options: BoardDetailQuery | None = None,
    ):
        query = options or BoardDetailQuery()
        await self._ready()
        where, params = sql.batch_where(source, batch_id=batch_id)
        row = await self.db.fetch_one(sql.aggregate_query(where), params)
        if row is None:
            raise LookupError("cron_batch_not_found")
        batch = batch_item(row)
        skipped_members = await self._skipped_members(
            row["receipt_id"],
            source,
        )
        members, total = await self._members(source, batch_id, query)
        events, event_total = await self._events(
            source,
            batch_id,
            query.event_page,
            query.event_limit,
            query.event_type,
            query.event_execution_id,
        )
        return {
            "batch": batch,
            "members": members,
            "skipped_members": skipped_members,
            "member_total": total,
            "member_page": query.member_page,
            "member_page_size": query.member_limit,
            "events": events,
            "event_total": event_total,
            "event_page": query.event_page,
            "event_page_size": query.event_limit,
        }

    async def _skipped_members(self, receipt_id, source):
        row = await self.db.fetch_one(
            f"SELECT response_json FROM {sql.RECEIPTS} "
            "WHERE receipt_id=%s AND source_id COLLATE utf8mb4_bin=%s",
            (receipt_id, source),
        )
        if row is None:
            return None
        try:
            response = json.loads(row["response_json"])
        except (TypeError, ValueError):
            return None
        skipped = (
            response.get("skipped_members")
            if isinstance(response, dict)
            else None
        )
        return skipped if isinstance(skipped, list) else None

    async def _members(self, source, batch_id, query: BoardDetailQuery):
        clauses = ["m.batch_id=%s", "m.source_id COLLATE utf8mb4_bin=%s"]
        params = [batch_id, source]
        for name, value in (
            ("r.status", query.member_status),
            ("m.member_role", query.member_role),
        ):
            if value:
                clauses.append(f"{name}=%s")
                params.append(value)
        if query.subtask_status:
            clauses.append(
                "(CASE WHEN NULLIF(r.settled_status,'') IS NOT NULL THEN r.settled_status "
                "WHEN r.status='success' THEN 'waiting_subtasks' ELSE 'unconfirmed' END)=%s",
            )
            params.append(query.subtask_status)
        if query.member_query:
            clauses.append(
                "(m.tenant_id LIKE %s ESCAPE '!' OR m.job_id LIKE %s ESCAPE '!' OR JSON_UNQUOTE(JSON_EXTRACT(r.spec_json,'$.name')) LIKE %s ESCAPE '!')",
            )
            params.extend([sql.like_text(query.member_query)] * 3)
        where = " AND ".join(clauses)
        count = await self.db.fetch_one(
            f"SELECT COUNT(*) AS total {sql.MEMBER_FROM} WHERE {where}",
            tuple(params),
        )
        rows = await self.db.fetch_all(
            "SELECT r.*,i.dispatch_meta_json AS initial_dispatch_meta_json,"
            "h.error_type AS history_error_type,h.error_message AS history_error_message,m.member_id,m.business_attempt,m.member_role,m.dispatch_order AS member_order,d.definition_version AS current_definition_version,s.management_status,s.dispatch_state "
            + sql.MEMBER_FROM
            + f"LEFT JOIN {sql.RUNS} i ON m.initial_execution_id=i.execution_id AND {sql.identity_join('m', 'i')} "
            + "LEFT JOIN swe_cron_executions h ON h.id=r.history_execution_id AND h.tenant_id=r.tenant_id AND h.tenant_id COLLATE utf8mb4_bin=r.tenant_id AND h.job_id=r.job_id AND h.job_id COLLATE utf8mb4_bin=r.job_id "
            + f" WHERE {where} ORDER BY m.dispatch_order,m.member_id LIMIT %s OFFSET %s",
            (
                *params,
                query.member_limit,
                (query.member_page - 1) * query.member_limit,
            ),
        )
        return [member_item(row) for row in rows], int(count["total"])

    async def _events(
        self,
        source,
        batch_id,
        page,
        limit,
        event_type,
        execution_id,
    ):
        # 普通入口先受理的首轮运行也属于批成员，不靠运行 kind 或元数据漏掉事实。
        selection, params = sql.event_selection(source, batch_id)
        joined = f"FROM ({selection}) selected JOIN {sql.EVENTS} e ON e.event_id=selected.event_id"
        where = "1=1"
        if event_type:
            where += " AND e.event_type=%s"
            params += (event_type,)
        if execution_id:
            where += " AND e.execution_id=%s AND e.execution_id COLLATE utf8mb4_bin=%s"
            params += (execution_id, execution_id)
        count = await self.db.fetch_one(
            f"SELECT COUNT(*) AS total {joined} WHERE {where}",
            params,
        )
        rows = await self.db.fetch_all(
            f"SELECT e.* {joined} WHERE {where} ORDER BY e.event_order DESC LIMIT %s OFFSET %s",
            (*params, limit, (page - 1) * limit),
        )
        items = []
        for row in rows:
            # 请求审计内保存的完整幂等响应不需要暴露到看板。
            detail = json.loads(row["details_json"])
            if row["event_type"] == "retry_request":
                response = detail.get("response", {})
                detail = {
                    name: response.get(name) for name in ("queued", "skipped")
                }
            items.append(
                {
                    "event_id": row["event_id"],
                    "event_type": row["event_type"],
                    "execution_id": row["execution_id"],
                    "member_id": row["member_id"],
                    "actor_id": row["actor_id"],
                    "occurred_at": sql.time_text(row["occurred_at"]),
                    "details": detail,
                },
            )
        return items, int(count["total"])
