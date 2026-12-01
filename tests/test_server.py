import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ["CSCLBOT_LOG_DIR"] = tempfile.mkdtemp()
os.environ["CSCLBOT_PREVIEW"] = "1"
os.environ["CSCLBOT_HASH_SALT"] = "test-salt"
os.environ["CSCLBOT_MIN_SECONDS"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import answer  # noqa: E402
import gate  # noqa: E402
import research_log  # noqa: E402
import server  # noqa: E402


class FakeSearcher:
    def __init__(self):
        self.calls = []

    def search(self, query, books=5, articles=4, per_doc=2, min_similarity=None):
        self.calls.append((query, books, articles, min_similarity))
        result = {
            "id": "elibrary:1.1", "group": "book", "cite": "(Stahl, 1975, p. 19)", "title": "The Alternative", "reference": "Stahl, G. (1975). The Alternative.",
            "similarity": 0.9, "license": None, "passages": [{"kind": "chunk", "text": "text of the book", "cite": "(Stahl, 1975, p. 19)"}],
        }
        return [result] if books else []


@pytest.fixture()
def client(monkeypatch):
    fake = FakeSearcher()
    monkeypatch.setattr(server, "get_searcher", lambda: fake)
    monkeypatch.setattr(server, "limiter", server.Limiter(usage_file=Path(tempfile.mkdtemp()) / "usage.json"))
    monkeypatch.setattr(server, "global_limit", gate.GlobalLimit(per_minute=100))
    c = TestClient(server.app)
    c.fake = fake
    return c


def enter(client):
    reply = client.post("/api/start", json={"agree": True}).json()
    assert reply["ok"]
    return reply["token"], reply["conversation"]


def ask(client, token, conversation, **extra):
    body = {"message": "What is group cognition?", "conversation": conversation, "elibrary": True, **extra}
    response = client.post("/api/chat", json=body, headers={"X-Session-Token": token})
    return [json.loads(line) for line in response.text.splitlines() if line]


def test_gate_tokens_reject_forged_expired_foreign_and_too_fast():
    token = gate.issue_token("abc", now=1000)
    assert gate.check_token(token, "abc", now=1000 + 3600) is None
    assert gate.check_token(token, "xyz", now=1000 + 3600) == "token belongs to another address"
    assert gate.check_token(token, "abc", now=1000 + 7 * 3600) == "session expired"
    assert gate.check_token(token[:-1] + "0", "abc", now=1000 + 3600) == "bad signature"
    assert gate.check_token("", "abc") == "missing or malformed session token"
    gate.MIN_SECONDS, saved = 2.0, gate.MIN_SECONDS
    try:
        assert gate.check_token(token, "abc", now=1000.5) == "too fast"
    finally:
        gate.MIN_SECONDS = saved


def test_entry_requires_the_agree_click(client):
    assert client.post("/api/start", json={"agree": False}).json()["ok"] is False
    assert client.get("/api/state").json()["policy_version"] == server.POLICY_VERSION


def test_questions_need_a_valid_token_an_empty_honeypot_and_a_source(client):
    token, conversation = enter(client)
    assert ask(client, "", conversation)[-1]["type"] == "error"
    assert ask(client, token, conversation, website="http://spam")[-1]["type"] == "error"
    assert "tick at least one source" in ask(client, token, conversation, elibrary=False)[-1]["message"]
    assert "shorten" in ask(client, token, conversation, message="x" * 601)[-1]["message"]


def test_a_question_is_answered_logged_and_uses_the_chosen_sources(client):
    token, conversation = enter(client)
    profile = {"role": "teacher", "interests": "scripts <b>and</b> scaffolding", "unknown": "dropped"}
    events = ask(client, token, conversation, profile=profile, elibrary_level="strict")
    result = events[-2]
    assert result["type"] == "result" and result["left"] == server.MAX_TURNS - 1 and result["profile_used"]
    assert result["retrieved"][0]["cite"] == "(Stahl, 1975, p. 19)"
    query, books, articles, floors = client.fake.calls[-1]
    assert (books, articles) == (4, 0) and floors == {"book": answer.LEVELS["strict"], "article": answer.LEVELS["balanced"]}
    row = json.loads(research_log.LOG_FILE.read_text(encoding="utf-8").splitlines()[-1])
    assert row["conversation"] == conversation and row["sources"] == {"ijcscl": None, "elibrary": "strict"}
    assert row["profile"] == {"role": "teacher", "interests": "scripts b and /b scaffolding"}
    assert "country" in row and "visitor" in row and "ip" not in row


def test_global_limit_and_conversation_length_are_enforced(client, monkeypatch):
    token, conversation = enter(client)
    monkeypatch.setattr(server, "global_limit", gate.GlobalLimit(per_minute=1))
    assert ask(client, token, conversation)[-1]["type"] == "done"
    assert "busy" in ask(client, token, conversation)[-1]["message"]
    monkeypatch.setattr(server, "global_limit", gate.GlobalLimit(per_minute=100))
    server.conversations[conversation]["turns"] = server.MAX_TURNS
    assert "reached" in ask(client, token, conversation)[-1]["message"]


def test_clean_profile_keeps_known_fields_as_short_plain_text():
    cleaned = answer.clean_profile({"name": "A\nB", "role": "x" * 500, "bogus": "y", "focus": "<script>"})
    assert cleaned["name"] == "A B" and len(cleaned["role"]) == 120 and "bogus" not in cleaned and "<" not in cleaned["focus"]


def test_research_log_prunes_old_entries_and_removes_a_conversation_on_request(tmp_path):
    path = tmp_path / "c.jsonl"
    rows = [
        {"timestamp_utc": "2020-01-01 00:00:00", "conversation": "old"},
        {"timestamp_utc": time.strftime("%Y-%m-%d %H:%M:%S"), "conversation": "keep"},
        {"timestamp_utc": time.strftime("%Y-%m-%d %H:%M:%S"), "conversation": "erase"},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    assert research_log.prune(path, remove_conversation="erase") == 2
    assert [json.loads(x)["conversation"] for x in path.read_text().splitlines()] == ["keep"]
