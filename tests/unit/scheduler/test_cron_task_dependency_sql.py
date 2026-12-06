# -*- coding: utf-8 -*-
"""静态核对依赖三张表的 DDL 与运行时结构契约一致。"""

import re
from pathlib import Path

from scheduler.app.services.cron.managed.schema import REQUIRED_COLUMNS

ROOT = Path(__file__).resolve().parents[3]
SQL = ROOT / "scripts/sql/cron_task_dependency.sql"
TABLES = (
    "swe_cron_dependencies",
    "swe_cron_dependency_checks",
    "swe_cron_batch_dependencies",
)
COLUMN = r"^\s{2}(\w+)\s+(?:VARCHAR|CHAR|BIGINT|INT|TINYINT|DATETIME|JSON)\b"


def _definitions():
    text = SQL.read_text(encoding="utf-8")
    return dict(
        re.findall(
            r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\) ENGINE=InnoDB[^;]*;",
            text,
            re.S,
        ),
    )


def test_manual_create_covers_exactly_dependency_tables():
    assert set(_definitions()) == set(TABLES)


def test_required_columns_are_declared():
    for table, body in _definitions().items():
        columns = set(re.findall(COLUMN, body, re.M))
        assert set(REQUIRED_COLUMNS[table].split()) <= columns, table


def test_every_column_has_chinese_comment():
    for table, body in _definitions().items():
        for line in body.splitlines():
            if re.match(COLUMN, line):
                assert re.search(r"COMMENT '[^']*[\u4e00-\u9fff]", line), line


def test_batch_dependency_indexes_exist():
    definitions = _definitions()
    checks = definitions["swe_cron_dependency_checks"]
    batches = definitions["swe_cron_batch_dependencies"]
    assert "idx_swe_cron_dependency_checks_batch" in checks
    assert "idx_swe_cron_dependency_checks_cleanup" in checks
    assert "idx_swe_cron_batch_dependencies_due" in batches
