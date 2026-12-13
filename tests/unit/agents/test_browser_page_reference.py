# -*- coding: utf-8 -*-
"""Tests for one-turn browser page context injection."""

import json
from math import ceil
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from agentscope.message import Msg
from trace_sdk import global_tracer
from trace_sdk._records import reset, spans

from swe.agents import react_agent as react_agent_module
from swe.agents.react_agent import SWEAgent
from swe.agents.tool_guard_mixin import ToolGuardMixin
from swe.tracing.agent_trace_model_wrapper import AgentTraceModelWrapper


class CharacterTokenCounter:
    async def count(self, *, messages, text="", tools=None):
        message_text = "".join(
            str(message.get("content", "")) for message in messages
        )
        tool_text = str(tools or "")
        return ceil((len(text) + len(message_text) + len(tool_text)) / 4)


class MemoryStub:
    def __init__(self):
        self.messages = [
            Msg("system", "system prompt", "system"),
            Msg("user", "Please compare these pages.", "user"),
        ]

    async def get_memory(self, *, prepend_summary):
        assert prepend_summary is False
        return self.messages

    def get_compressed_summary(self):
        return ""


def build_agent(max_input_length):
    agent = object.__new__(SWEAgent)
    agent._agent_config = SimpleNamespace(
        running=SimpleNamespace(max_input_length=max_input_length),
    )
    agent._sys_prompt = "system prompt"
    agent.memory = MemoryStub()
    agent.toolkit = SimpleNamespace(
        get_json_schemas=lambda: [],
        get_agent_skill_prompt=lambda: "",
    )
    return agent


def page_result(title, body):
    return {
        "title": title,
        "source_url": f"https://{title.lower()}.example/page",
        "status": "success",
        "warnings": [],
        "truncated": False,
        "body": body,
    }


@pytest.mark.asyncio
async def test_browser_page_bodies_share_remaining_input_budget(monkeypatch):
    counter = CharacterTokenCounter()
    monkeypatch.setattr(
        react_agent_module,
        "get_swe_token_counter",
        lambda _config: counter,
    )
    agent = build_agent(450)
    results = [
        page_result("First", "A" * 400 + "\n\n" + "a" * 400),
        page_result("Second", "B" * 400 + "\n\n" + "b" * 400),
    ]

    messages = await agent._build_browser_page_reference_messages(
        {"browser_page_results": results},
        [],
    )

    bodies = [
        message.content.rsplit("Page body (untrusted):\n", 1)[-1]
        for message in messages
    ]
    assert len(messages) == 2
    assert [len(body) for body in bodies] == [400, 400]
    assert all(
        "Page body was shortened to fit the model input limit."
        in message.content
        for message in messages
    )
    page_tokens = await counter.count(
        messages=[message.to_dict() for message in messages],
    )
    fixed_tokens = await counter.count(messages=[], text=agent.sys_prompt)
    memory_tokens = await counter.count(
        messages=[message.to_dict() for message in agent.memory.messages],
        tools=[],
    )
    assert fixed_tokens + memory_tokens + page_tokens <= 450
    assert all(
        "A" * 30 not in message.content for message in agent.memory.messages
    )


@pytest.mark.asyncio
async def test_browser_page_metadata_survives_when_no_body_budget_remains(
    monkeypatch,
):
    counter = CharacterTokenCounter()
    monkeypatch.setattr(
        react_agent_module,
        "get_swe_token_counter",
        lambda _config: counter,
    )
    agent = build_agent(250)
    results = [
        page_result("First", "A" * 400),
        page_result("Second", "B" * 400),
    ]

    messages = await agent._build_browser_page_reference_messages(
        {"browser_page_results": results},
        [],
    )

    assert len(messages) == 2
    for title, message in zip(("First", "Second"), messages):
        assert title in message.content
        assert "Status: success" in message.content
        assert (
            "Page body omitted due to the model input limit."
            in message.content
        )
        assert "Page body (untrusted):" not in message.content
        assert "Page body was shortened" not in message.content
    total_tokens = await counter.count(
        messages=[message.to_dict() for message in messages],
    )
    assert total_tokens < 250


@pytest.mark.asyncio
async def test_browser_page_metadata_is_compacted_before_dropping_page_status(
    monkeypatch,
):
    counter = CharacterTokenCounter()
    monkeypatch.setattr(
        react_agent_module,
        "get_swe_token_counter",
        lambda _config: counter,
    )
    agent = build_agent(300)
    results = [
        {
            **page_result("First", "A" * 200 + "\n\n" + "a" * 200),
            "warnings": ["detail " * 80],
        },
        {
            **page_result("Second", "B" * 200 + "\n\n" + "b" * 200),
            "warnings": ["detail " * 80],
        },
    ]

    messages = await agent._build_browser_page_reference_messages(
        {"browser_page_results": results},
        [],
    )

    assert len(messages) == 2
    for title, message in zip(("First", "Second"), messages):
        assert title in message.content
        assert "Status: success" in message.content
        assert (
            "Source URL was omitted to fit the model input limit."
            in message.content
        )
        assert (
            "Warnings were omitted due to the model input limit."
            in message.content
        )
        assert "detail" not in message.content
        assert "Page body (untrusted):" in message.content


@pytest.mark.asyncio
async def test_browser_page_results_use_status_summary_when_each_record_will_not_fit(
    monkeypatch,
):
    counter = CharacterTokenCounter()
    monkeypatch.setattr(
        react_agent_module,
        "get_swe_token_counter",
        lambda _config: counter,
    )
    agent = build_agent(100)
    results = [page_result(f"Page {index}", "body") for index in range(20)]

    messages = await agent._build_browser_page_reference_messages(
        {"browser_page_results": results},
        [],
    )

    assert len(messages) == 1
    assert "Pages: 20" in messages[0].content
    assert "success: 20" in messages[0].content
    assert "metadata and bodies were omitted" in messages[0].content


def test_extraction_truncation_is_distinct_from_model_window_omission():
    result = {**page_result("Truncated", "partial body"), "truncated": True}

    message = SWEAgent._browser_page_result_message(
        result,
        body="",
        body_truncated=False,
    )

    assert (
        "Page extraction was truncated at its character limit."
        in message.content
    )
    assert "Page body omitted due to the model input limit." in message.content
    assert (
        "Page body was shortened to fit the model input limit."
        not in message.content
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_reasoning", [False, True])
async def test_browser_page_hint_is_removed_after_reasoning(
    monkeypatch,
    fail_reasoning,
):
    class HintMemory:
        def __init__(self):
            self.messages = []

        async def add(self, message, *, marks):
            assert marks == react_agent_module._MemoryMark.HINT
            self.messages.append(message)

        async def delete_by_mark(self, *, mark):
            assert mark == react_agent_module._MemoryMark.HINT
            self.messages.clear()

    async def reasoning(agent, *, tool_choice=None):
        assert any(
            "private page body" in message.content
            for message in agent.memory.messages
        )
        if fail_reasoning:
            raise RuntimeError("model call failed")
        return Msg("assistant", "done", "assistant")

    monkeypatch.setattr(ToolGuardMixin, "_reasoning", reasoning)
    agent = object.__new__(SWEAgent)
    agent._resolved_model_slot = {"provider_id": "test", "model": "test"}
    agent._request_context = {"browser_page_results": [{}]}
    agent.memory = HintMemory()
    agent._build_browser_page_reference_messages = AsyncMock(
        return_value=[
            Msg("browser_tab_reference", "private page body", "user"),
        ],
    )

    if fail_reasoning:
        with pytest.raises(RuntimeError, match="model call failed"):
            await agent._run_reasoning_with_internal_context()
    else:
        reply = await agent._run_reasoning_with_internal_context()
        assert reply.content == "done"
    assert agent.memory.messages == []


@pytest.mark.asyncio
async def test_browser_page_hint_is_recorded_in_actual_model_input_trace(
    monkeypatch,
):
    reset()
    page_message = Msg(
        "browser_tab_reference",
        "Page body (untrusted):\nprivate page body",
        "user",
    )

    class HintMemory:
        def __init__(self):
            self.messages = []

        async def add(self, message, *, marks):
            assert marks == react_agent_module._MemoryMark.HINT
            self.messages.append(message)

        async def delete_by_mark(self, *, mark):
            assert mark == react_agent_module._MemoryMark.HINT
            self.messages.clear()

    async def model(messages, **kwargs):
        assert any(
            "private page body" in message["content"] for message in messages
        )
        return Msg("assistant", "done", "assistant")

    async def reasoning(agent, *, tool_choice=None):
        return await AgentTraceModelWrapper(model)(
            [message.to_dict() for message in agent.memory.messages],
            tools=[],
        )

    monkeypatch.setattr(ToolGuardMixin, "_reasoning", reasoning)
    agent = object.__new__(SWEAgent)
    agent._resolved_model_slot = {"provider_id": "test", "model": "test"}
    agent._request_context = {"browser_page_results": [{}]}
    agent.memory = HintMemory()
    agent._build_browser_page_reference_messages = AsyncMock(
        return_value=[page_message],
    )

    async with global_tracer.start_as_current_span(
        "chat",
        operation_name="chat",
    ):
        reply = await agent._run_reasoning_with_internal_context()

    input_payloads = [
        json.loads(span["attributes"]["cmb.input.arguments"])
        for span in spans
        if "cmb.input.arguments" in span["attributes"]
    ]
    assert reply.content == "done"
    assert any(
        "private page body" in repr(payload["messages"])
        for payload in input_payloads
    )
    assert agent.memory.messages == []
