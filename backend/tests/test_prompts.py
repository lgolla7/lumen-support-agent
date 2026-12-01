from app.agent.prompts import trim_history


def test_trim_never_starts_with_orphan_tool_message():
    msgs = [
        {"role": "user", "content": "a"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]},
        {"role": "tool", "tool_call_id": "1", "content": "{}"},
        {"role": "assistant", "content": "done"},
        {"role": "user", "content": "b"},
        {"role": "assistant", "content": "ok"},
    ]
    trimmed = trim_history(msgs, max_messages=4)
    assert trimmed[0] == {"role": "user", "content": "b"}
