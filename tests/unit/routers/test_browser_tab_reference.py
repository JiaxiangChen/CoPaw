# -*- coding: utf-8 -*-
from __future__ import annotations

import pytest

from swe.app.routers.console import _extract_browser_page_results


def test_browser_page_results_are_sanitized_and_bounded() -> None:
    results = _extract_browser_page_results(
        {
            "browser_page_results": [
                {
                    "title": "Page",
                    "sourceUrl": "https://example.com/docs?q=secret#section",
                    "status": "success",
                    "warnings": [],
                    "truncated": False,
                    "body": "visible text",
                },
            ],
        },
    )

    assert results == [
        {
            "title": "Page",
            "source_url": "https://example.com/docs",
            "status": "success",
            "warnings": [],
            "truncated": False,
            "body": "visible text",
        },
    ]


def test_browser_page_results_reject_unsupported_source_urls() -> None:
    with pytest.raises(ValueError, match="browser page source URL"):
        _extract_browser_page_results(
            {
                "browser_page_results": [
                    {
                        "title": "Page",
                        "sourceUrl": "javascript:alert(1)",
                        "status": "success",
                        "body": "visible text",
                    },
                ],
            },
        )


def test_browser_page_result_body_is_limited_to_the_extension_cap() -> None:
    results = _extract_browser_page_results(
        {
            "browser_page_results": [
                {
                    "title": "Page",
                    "sourceUrl": "https://example.com/",
                    "status": "success",
                    "body": "x" * 100001,
                },
            ],
        },
    )

    assert len(results[0]["body"]) == 100000
