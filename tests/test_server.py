import json
import os
import sys
import tempfile
import time
import zlib
from pathlib import Path

os.environ["CSCLBOT_LOG_DIR"] = tempfile.mkdtemp()
os.environ["CSCLBOT_PREVIEW"] = "1"
os.environ["CSCLBOT_HASH_SALT"] = "test-salt"
os.environ["CSCLBOT_MIN_SECONDS"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import answer  # noqa: E402
import external  # noqa: E402
import gate  # noqa: E402
import research_log  # noqa: E402
import server  # noqa: E402
from recall import SessionMemory  # noqa: E402


class FakeModel:
    """Bag-of-words vectors, so that texts sharing words are similar."""

    def encode(self, text, normalize_embeddings=True):
        vector = np.zeros(64)
        for word in text.lower().split():
            vector[zlib.crc32(word.strip("?.,:").encode()) % 64] += 1
        return vector / (np.linalg.norm(vector) or 1)


class FakeSearcher:
    def __init__(self):
        self.calls = []
        self.model = FakeModel()

    def search(self, query, books=5, articles=4, per_doc=2, min_similarity=None, ai=0):
        self.calls.append((query, books, articles, min_similarity, ai))
        result = {
            "id": "elibrary:1.1", "group": "book", "cite": "(Stahl, 1975, p. 19)", "title": "The Alternative", "reference": "Stahl, G. (1975). The Alternative.",
            "similarity": 0.9, "license": None, "passages": [{"kind": "chunk", "text": "text of the book", "cite": "(Stahl, 1975, p. 19)"}],
        }
        return [result] if books else []


@pytest.fixture()
def client(monkeypatch):
    fake = FakeSearcher()
    monkeypatch.setattr(server, "get_searcher", lambda: fake)
    monkeypatch.setattr(server, "memory", None)
    monkeypatch.setattr(server, "limiter", server.Limiter(usage_file=Path(tempfile.mkdtemp()) / "usage.json"))
    monkeypatch.setattr(server, "global_limit", gate.GlobalLimit(per_minute=100))
    c = TestClient(server.app)
    c.fake = fake
    return c


def enter(client):
    reply = client.post("/api/start", json={"agree": True}).json()
    assert reply["ok"]
    return reply["token"], reply["visit"]


def ask(client, token, visit, **extra):
    body = {"message": "What is group cognition?", "elibrary": True, **extra}
    response = client.post("/api/chat", json=body, headers={"X-Session-Token": token})
    return [json.loads(line) for line in response.text.splitlines() if line]


def test_gate_tokens_reject_forged_expired_foreign_and_too_fast():
    token = gate.issue_token("abc", now=1000)
    assert gate.check_token(token, "abc", now=1000 + 3600) is None
    assert gate.check_token(token, "xyz", now=1000 + 3600) == "token belongs to another address"
    assert gate.check_token(token, "abc", now=1000 + 7 * 3600) == "session expired"
    assert gate.check_token(token[:-1] + ("1" if token[-1] == "0" else "0"), "abc", now=1000 + 3600) == "bad signature"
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
    assert result["type"] == "result" and result["left"] == 7 and result["profile_used"]
    assert result["retrieved"][0]["cite"] == "(Stahl, 1975, p. 19)"
    query, books, articles, floors, ai = client.fake.calls[-1]
    assert (books, articles, ai) == (4, 0, 0) and floors == {"book": answer.LEVELS["strict"], "article": answer.LEVELS["balanced"], "ai": answer.AI_LEVELS["balanced"]}
    row = json.loads(research_log.LOG_FILE.read_text(encoding="utf-8").splitlines()[-1])
    assert row["conversation"] == conversation and row["sources"] == {"earlier": None, "ijcscl": None, "elibrary": "strict", "ai_papers": None, "web": None, "papers": None}
    assert row["profile"] == {"role": "teacher", "interests": "scripts b and /b scaffolding"}
    assert "country" in row and "visitor" in row and "ip" not in row


def test_global_limit_is_enforced(client, monkeypatch):
    token, conversation = enter(client)
    monkeypatch.setattr(server, "global_limit", gate.GlobalLimit(per_minute=1))
    assert ask(client, token, conversation)[-1]["type"] == "done"
    assert "busy" in ask(client, token, conversation)[-1]["message"]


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


def test_web_and_paper_results_are_numbered_cited_and_never_quoted_or_logged():
    web = external.result("web", "https://www.example.org/a", "A page", "example.org, n.d.", "example.org. (n.d.). A page. https://www.example.org/a", "web", "a short snippet with several words", "https://www.example.org/a", "Brave Search")
    paper = external.paper("OpenAlex", "10.1/x", "Scripts for learning", ["Ann Lee", "Bo Chen"], 2020, "ijCSCL", "https://doi.org/10.1/x", "An abstract of the paper.")
    sources = answer.build_sources([web, paper])
    assert [s["n"] for s in sources] == [1, 2]
    book = {"id": "b", "group": "book", "type": "book_chapter", "cite": "(S, 1)", "cite_short": "S, 1", "title": "t", "passages": [{"kind": "chunk", "text": "x", "cite": "(S, 1)", "pages": "1"}]}
    prompt = answer.format_sources(answer.build_sources([book, web, paper]))
    assert "Today's date" in answer.user_message(answer.build_sources([web]), [web], "q", "q", []) and "Today's date" not in answer.user_message(answer.build_sources([paper]), [paper], "q", "q", [])
    assert "web result from https://www.example.org/a" in prompt and "paper record" in prompt and "book chapter, passage" in prompt
    text, cited, _ = answer.link_citations("Claim one [S1]. Claim two [S2].", sources)
    assert "(example.org, n.d.)" in text and "(Lee & Chen, 2020)" in text
    assert "Lee, A., & Chen, B. (2020). Scripts for learning. ijCSCL. https://doi.org/10.1/x" == paper["reference"]
    assert answer.check_quotes('He said "a short snippet with several words" exactly.', sources) == ['quotes an article summary: "a short snippet with several words"']


def test_web_budget_stops_at_the_daily_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(external, "BUDGET_FILE", tmp_path / "budget.json")
    monkeypatch.setattr(external, "BRAVE_DAILY_CAP", 2)
    assert [external.take_web_budget() for _ in range(3)] == [True, True, False]


def test_web_is_offered_only_with_a_key_and_paper_results_reach_the_answer(client, monkeypatch):
    monkeypatch.delenv("BRAVE_API_KEY", raising=False)
    assert client.get("/api/state").json()["sources"]["web"]["available"] is False
    monkeypatch.setenv("BRAVE_API_KEY", "k")
    assert client.get("/api/state").json()["sources"]["web"]["available"] is True
    paper = external.paper("ERIC", "EJ1", "Scripts", ["Ann Lee"], 2019, "Journal", "https://eric.ed.gov/?id=EJ1", "Abstract.")
    web = external.result("web", "https://x.org/p", "P", "x.org, n.d.", "x.org. (n.d.). P. https://x.org/p", "web", "snippet", "https://x.org/p", "Brave Search")
    monkeypatch.setattr(external, "search_papers", lambda q: ([paper], ["arXiv"]))
    monkeypatch.setattr(external, "search_web", lambda q: [web])
    token, conversation = enter(client)
    events = ask(client, token, conversation, elibrary=False, web=True, papers=True)
    result = next(e for e in events if e["type"] == "result")
    assert {r["group"] for r in result["retrieved"]} == {"paper", "web"} and result["notes"] == ["Some paper sources did not answer: arXiv."]
    logged = [json.loads(x) for x in (research_log.LOG_FILE).read_text().splitlines()][-1]
    assert logged["sources"]["web"] == "on" and all(r["group"] != "web" for r in logged["retrieved"]) and "x.org" not in json.dumps(logged)


def test_ai_papers_are_searched_with_their_own_level_and_section_summaries_are_not_quotable(client):
    token, conversation = enter(client)
    ask(client, token, conversation, elibrary=False, ai_papers=True, ai_papers_level="strict")
    query, books, articles, floors, ai = client.fake.calls[-1]
    assert (books, articles, ai) == (0, 0, 3) and floors["ai"] == answer.AI_LEVELS["strict"] == 0.85
    doc = {"id": "ai:x", "group": "ai", "type": "preprint", "cite": "(Lee, 2024, pp. 3–4)", "cite_short": "Lee, 2024", "title": "t", "passages": [{"kind": "section_summary", "text": "this section shows several interesting findings", "cite": "(Lee, 2024, pp. 3–4)", "pages": "3–4"}]}
    sources = answer.build_sources([doc])
    assert "section summary (do not quote)" in answer.format_sources(sources)
    assert answer.check_quotes('It says "this section shows several interesting findings".', sources) == ['quotes an article summary: "this section shows several interesting findings"']


def test_cloudflare_headers_are_trusted_only_when_the_app_is_behind_cloudflare(monkeypatch):
    class Req:
        def __init__(self, headers):
            self.headers, self.client = headers, None

    headers = {"x-forwarded-for": "9.9.9.9, 172.64.0.1", "cf-connecting-ip": "203.0.113.7", "cf-ipcountry": "FR"}
    monkeypatch.setattr(server, "BEHIND_CLOUDFLARE", False)
    assert server.client_ip(Req(headers)) == "172.64.0.1"
    monkeypatch.setattr(server, "BEHIND_CLOUDFLARE", True)
    assert server.client_ip(Req(headers)) == "203.0.113.7"
    assert server.client_ip(Req({**headers, "cf-connecting-ip": "not an address"})) == "172.64.0.1"


def test_earlier_questions_give_the_last_three_and_relevant_older_ones_of_this_visit_only(client):
    token, visit = enter(client)
    for topic in ["alpha scripts", "beta chat", "gamma maps", "delta tutors", "epsilon pairs"]:
        ask(client, token, visit, **{"message": f"question about {topic}"})
    events = ask(client, token, visit, **{"message": "tell me more about alpha scripts", "earlier": True, "earlier_level": "off"})
    result = next(e for e in events if e["type"] == "result")
    got = [(r["kind"], r["q"]) for r in result["earlier"]]
    # older ones first (best match first), then the last three in order, whatever their topic
    assert got[:2] == [("relevant", "question about alpha scripts"), ("relevant", "question about beta chat")]
    assert got[2:] == [("recent", "question about gamma maps"), ("recent", "question about delta tutors"), ("recent", "question about epsilon pairs")]
    assert result["sources"]["earlier"] == "off"
    # unticked: every question stands alone
    alone = next(e for e in ask(client, token, visit, **{"message": "tell me more about beta chat"}) if e["type"] == "result")
    assert alone["earlier"] == [] and alone["sources"]["earlier"] is None


def test_forgetting_and_other_visits_and_earlier_questions_as_the_only_source(client):
    token, visit = enter(client)
    ask(client, token, visit, **{"message": "group cognition and shared meaning"})
    assert client.post("/api/visit", headers={"X-Session-Token": token}).json()["visit"] == visit  # a reload keeps the visit id
    next_q = {"message": "group cognition and shared meaning again", "earlier": True, "earlier_level": "off"}
    assert [r["q"] for r in next(e for e in ask(client, token, visit, **next_q) if e["type"] == "result")["earlier"]][0] == "group cognition and shared meaning"
    assert client.post("/api/forget", headers={"X-Session-Token": token}).json() == {"ok": True}
    assert next(e for e in ask(client, token, visit, **next_q) if e["type"] == "result")["earlier"] == []
    other_token, other_visit = enter(client)  # another browser tab: its own, empty memory
    assert other_visit != visit
    assert next(e for e in ask(client, other_token, other_visit, **next_q) if e["type"] == "result")["earlier"] == []
    assert "also tick a source" in ask(client, token, visit, **{"message": "group cognition", "earlier": True, "elibrary": False})[-1]["message"]


def test_session_memory_picks_older_questions_by_relevance_and_always_keeps_the_last_three():
    model = FakeModel()
    memory = SessionMemory(lambda text, kind: model.encode(text))
    for n, topic in enumerate(["alpha scripts", "beta chat", "gamma maps", "delta tutors", "epsilon pairs"], 1):
        memory.remember("tok", f"question about {topic}", f"answer {n} about {topic}")
    assert memory.turns("tok") == 5
    found = memory.earlier("tok", "tell me more about alpha scripts", "off")
    assert [(r["kind"], r["q"]) for r in found] == [
        ("relevant", "question about alpha scripts"), ("relevant", "question about beta chat"),
        ("recent", "question about gamma maps"), ("recent", "question about delta tutors"), ("recent", "question about epsilon pairs")]
    unrelated = memory.earlier("tok", "zebra quantum banana", "strict")  # a distant question still gets the last three, but no older ones
    assert [r["kind"] for r in unrelated] == ["recent", "recent", "recent"]
    memory.forget("tok")
    assert memory.earlier("tok", "alpha scripts", "off") == [] and memory.turns("tok") == 5
    assert SessionMemory.visit_id("tok") == SessionMemory.visit_id("tok") != SessionMemory.visit_id("other")
