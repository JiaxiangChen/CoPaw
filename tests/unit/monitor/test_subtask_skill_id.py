# -*- coding: utf-8 -*-
"""Subtask skill selection takes precedence over job skill configuration."""

from unittest.mock import Mock

from monitor.app.services.subtask.query_service import QueryService


def test_index_uses_each_subtasks_skill_or_job_fallback():
    service = QueryService()
    service._build_result_index_row = Mock(
        side_effect=lambda execution, subtask, skill, *args: (
            subtask["task_id"],
            skill,
        ),
    )
    rows = service._build_result_index_rows_for_execution(
        {},
        [
            {"task_id": "explicit", "skill_id": " override "},
            {"task_id": "missing"},
            {"task_id": "blank", "skill_id": "  "},
        ],
        ["job-a", "job-b"],
        {},
    )
    assert rows == [
        ("explicit", "override"),
        ("missing", "job-a"),
        ("missing", "job-b"),
        ("blank", "job-a"),
        ("blank", "job-b"),
    ]


def test_explicit_subtask_skill_does_not_require_job_skills():
    service = QueryService()
    service._build_result_index_row = Mock(
        return_value={"skill_id": "override"},
    )
    rows = service._build_result_index_rows_for_execution(
        {},
        [{"skill_id": "override"}, {}],
        [],
        {},
    )
    assert rows == [{"skill_id": "override"}]
