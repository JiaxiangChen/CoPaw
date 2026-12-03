from datetime import datetime, timezone
from types import SimpleNamespace

from swe.app.runner import chat_index
from swe.app.runner.hidden_context_injection import HIDDEN_CONTEXT_METADATA_KEY


class Reservation:
    def __init__(self):
        self.payload = None
        self.size = 0

    def grow(self, size):
        self.size += size
        return self.size < 10000

    def submit(self, payload):
        self.payload = payload

    def discard(self):
        pass


class Store:
    def __init__(self):
        self.writes = []

    def reserve(self, document):
        reservation = Reservation()
        self.writes.append((document, reservation))
        return reservation


def test_committed_messages_filter_history_and_hidden_text(monkeypatch):
    monkeypatch.setenv("SWE_CHAT_SEARCH_ENABLED", "true")
    store = Store()
    monkeypatch.setattr(chat_index, "get_content_store", lambda: store)
    scope = SimpleNamespace(
        service_unit_id="s", source_id="source", tenant_id="t", agent_id="a"
    )
    owner = SimpleNamespace(
        _chat_manager=SimpleNamespace(_repo=SimpleNamespace(scope=scope))
    )
    chat = SimpleNamespace(id="c", user_id="u", channel="console")
    old = {"id": "old", "role": "assistant", "content": "old"}
    execution = SimpleNamespace(
        state={
            "agent": {"memory": {"content": [[old, []]]}},
            "turn_states": {},
        }
    )
    request = SimpleNamespace(channel="console", skip_history=False)
    chat_index.begin_capture(execution, request)
    user = {
        "id": "q",
        "role": "user",
        "content": "visible secret",
        "metadata": {
            HIDDEN_CONTEXT_METADATA_KEY: {
                "visible_text": "visible",
                "suffix": " secret",
            }
        },
    }
    execution.state["turn_states"]["q"] = {"message": user}
    chat_index.admitted(execution, "q", True)
    chat_index.index_admitted(owner, execution, chat)
    execution.state["agent"]["memory"]["content"].append(
        [
            {
                "id": "new",
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "secret"},
                    {"type": "text", "text": "answer"},
                    {"type": "tool_use", "input": "secret"},
                ],
            },
            [],
        ]
    )
    chat_index.index_committed(owner, execution, chat)
    chat_index.index_committed(owner, execution, chat)
    assert [
        (doc.message_key, reservation.payload)
        for doc, reservation in store.writes
    ] == [("q", {"text": "visible"}), ("new", {"text": "answer"})]
    assert store.writes[0][0].scope == chat_index.ContentScope(
        "s", "source", "t", "a"
    )


def test_disabled_and_reconnect_do_not_index(monkeypatch):
    monkeypatch.setenv("SWE_CHAT_SEARCH_ENABLED", "true")
    execution = SimpleNamespace(
        state={
            "turn_states": {"q": {"message": {"role": "user", "content": "x"}}}
        }
    )
    chat_index.begin_capture(
        execution, SimpleNamespace(channel="console", skip_history=False)
    )
    chat_index.admitted(execution, "q", False)
    assert not hasattr(execution, "chat_index_user")
    monkeypatch.setenv("SWE_CHAT_SEARCH_ENABLED", "false")
    execution = SimpleNamespace(state={})
    chat_index.begin_capture(
        execution, SimpleNamespace(channel="console", skip_history=False)
    )
    assert not hasattr(execution, "chat_index_existing")


def test_writer_failure_does_not_interrupt_chat(monkeypatch):
    monkeypatch.setenv("SWE_CHAT_SEARCH_ENABLED", "true")
    monkeypatch.setattr(
        chat_index,
        "get_content_store",
        lambda: (_ for _ in ()).throw(RuntimeError("unavailable")),
    )
    scope = SimpleNamespace(
        service_unit_id="s", source_id="source", tenant_id="t", agent_id="a"
    )
    owner = SimpleNamespace(
        _chat_manager=SimpleNamespace(_repo=SimpleNamespace(scope=scope))
    )
    chat = SimpleNamespace(id="c", user_id="u", channel="console")
    chat_index.index_message(
        owner,
        chat,
        {"role": "assistant", "content": "answer"},
        "id",
        datetime.now(timezone.utc),
    )
