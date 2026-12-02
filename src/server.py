"""CSCLbot server: the MYbot-style page (src/web/) on top of the existing search and Claude answers.

Endpoints
  GET  /              the page            GET /about   the policy text (also shown in the page)
  GET  /api/state     what the page needs: sources, limits, gate type, policy version
  POST /api/start     the entry gate: "I agree and continue" (+ Turnstile) -> session token, visit id
  POST /api/visit     visit id and questions left (page reload);  POST /api/forget  clears the visit's earlier questions
  POST /api/chat      one question (newline-delimited JSON events: status, result, done | error)

Guards on /api/chat, in order: session token (src/gate.py), empty honeypot field, question length,
per-visitor limits and spend cap (src/limits.py), global questions-per-minute limit.
A visit is one browser tab (its session token); there are no conversations: the last 3 questions of the visit and, if
relevant, older ones are given to the model when "Earlier questions" is ticked (src/recall.py). The log's `conversation`
column holds the visit id.
Every question is logged to usage.csv (src/usage_log.py) and conversations.jsonl (src/research_log.py).

Run: ANTHROPIC_API_KEY=... .venv/bin/uvicorn server:app --app-dir src --port 7860
Preview without a language model (lists the retrieved passages): CSCLBOT_PREVIEW=1 (no key needed).
Environment: see gate.py, limits.py, usage_log.py; CSCLBOT_PROXY_HOPS (1 behind the Azure ingress); CSCLBOT_BEHIND_CLOUDFLARE=1 (trust CF-Connecting-IP and CF-IPCountry).
"""
from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

import external
import gate
from answer import DEFAULT_MODEL, ask, build_sources, floors
from limits import Limiter, cost_usd
from recall import SessionMemory
from research_log import log_turn
from usage_log import country_for, log_event, visitor_id

WEB = Path(__file__).resolve().parent / "web"
NO_CACHE = {"Cache-Control": "no-cache"}  # browsers check for a new page version each time (policy text changes must show at once)
POLICY_VERSION = "2026-12-03"
PREVIEW = os.environ.get("CSCLBOT_PREVIEW") == "1"
PROXY_HOPS = int(os.environ.get("CSCLBOT_PROXY_HOPS", "1"))
# Set to 1 only when every request really comes through Cloudflare (the app's ingress is limited to Cloudflare's
# addresses): then Cloudflare's visitor address and country headers are trusted. Otherwise they could be forged.
BEHIND_CLOUDFLARE = os.environ.get("CSCLBOT_BEHIND_CLOUDFLARE") == "1"
MAX_QUESTION_CHARS = 600
Level = Literal["off", "balanced", "strict"]

app = FastAPI(title="CSCLbot")
limiter = Limiter()
global_limit = gate.GlobalLimit()
searcher = None
searcher_lock = threading.Lock()


def client_ip(request: Request) -> str:
    """Visitor address: Cloudflare's CF-Connecting-IP when behind Cloudflare, else the entry the trusted proxy
    appended to X-Forwarded-For (earlier ones can be forged)."""
    if BEHIND_CLOUDFLARE:
        try:
            return str(ipaddress.ip_address(request.headers.get("cf-connecting-ip", "").strip()))
        except ValueError:
            pass
    forwarded = [p.strip() for p in request.headers.get("x-forwarded-for", "").split(",") if p.strip()]
    if forwarded:
        return forwarded[-PROXY_HOPS] if len(forwarded) >= PROXY_HOPS else forwarded[0]
    return request.client.host if request.client else "unknown"


def get_searcher():
    global searcher
    with searcher_lock:
        if searcher is None:
            from search import Searcher

            searcher = Searcher()
    return searcher


memory = None


def get_memory() -> SessionMemory:
    """Memory of the earlier questions of each visit (in memory only, see recall.py)."""
    global memory
    if memory is None:
        prefix = {"passage": "passage: ", "query": "query: "}
        memory = SessionMemory(lambda text, kind: get_searcher().model.encode(prefix[kind] + text, normalize_embeddings=True))
    return memory


class Start(BaseModel):
    agree: bool = False
    turnstile: str = ""


class Chat(BaseModel):
    message: str
    earlier: bool = False
    ijcscl: bool = False
    elibrary: bool = False
    ai_papers: bool = False
    web: bool = False
    papers: bool = False
    earlier_level: Level = "balanced"
    ijcscl_level: Level = "balanced"
    ai_papers_level: Level = "balanced"
    elibrary_level: Level = "balanced"
    profile: dict[str, str] = {}
    website: str = ""  # honeypot: people never see this field


def event(kind: str, **data) -> bytes:
    return (json.dumps({"type": kind, **data}, ensure_ascii=False) + "\n").encode()


@app.get("/")
def index() -> FileResponse:
    return FileResponse(WEB / "index.html", headers=NO_CACHE)


@app.get("/about")
def about() -> FileResponse:
    return FileResponse(WEB / "about.html", headers=NO_CACHE)


@app.get("/api/state")
def state() -> dict:
    return {
        "title": "CSCLbot",
        "model": "preview (no language model)" if PREVIEW else DEFAULT_MODEL,
        "policy_version": POLICY_VERSION,
        "gate": {"type": "turnstile" if gate.TURNSTILE_SECRET else "none", "site_key": gate.TURNSTILE_SITE_KEY},
        "sources": {
            "ijcscl": {"available": True},
            "elibrary": {"available": True},
            "ai_papers": {"available": True},
            "web": {"available": external.web_available(), "note": "" if external.web_available() else "Coming soon."},
            "papers": {"available": True},
            "earlier": {"available": True},
        },
        "limits": {"max_question_chars": MAX_QUESTION_CHARS, "hourly": limiter.hourly, "daily": limiter.daily},
    }


@app.post("/api/start")
def start(body: Start, request: Request) -> dict:
    ip = client_ip(request)
    who = {"country": country_for(ip, dict(request.headers) if BEHIND_CLOUDFLARE else {}), "visitor": visitor_id(ip)}
    if not body.agree:
        return {"ok": False, "message": "Please read the information and press the agree button to continue."}
    if not gate.verify_turnstile(body.turnstile, ip):
        log_event(event="blocked", note="turnstile failed", **who)
        return {"ok": False, "message": "The check could not be completed. Please reload the page and try again."}
    token = gate.issue_token(who["visitor"])
    visit = SessionMemory.visit_id(token)
    log_event(event="agreed", note=f"policy {POLICY_VERSION}", conversation=visit, **who)
    return {"ok": True, "token": token, "visit": visit, "left": limiter.remaining(ip)}


def valid_session(request: Request) -> tuple[str, str | None]:
    """(token, reason it is refused or None). The minimum-age rule only applies to questions, so a reload right after the gate is fine."""
    token = request.headers.get("x-session-token", "")
    return token, gate.check_token(token, visitor_id(client_ip(request)), now=time.time() + gate.MIN_SECONDS)


@app.post("/api/visit")
def visit(request: Request) -> dict:
    """Visit id and questions left, for a visitor who already passed the gate (page reload)."""
    token, refused = valid_session(request)
    if refused:
        return {"ok": False, "message": refused}
    return {"ok": True, "visit": SessionMemory.visit_id(token), "left": limiter.remaining(client_ip(request))}


@app.post("/api/forget")
def forget(request: Request) -> dict:
    """"Forget earlier questions": clears the memory of this visit."""
    token, refused = valid_session(request)
    if refused:
        return {"ok": False, "message": refused}
    get_memory().forget(token)
    log_event(event="forgot", conversation=SessionMemory.visit_id(token), country="", visitor=visitor_id(client_ip(request)))
    return {"ok": True}


def preview_ask(question: str, profile: dict, levels: dict, books: int, articles: int, ai: int = 0, outside=None) -> dict:
    """Stand-in for ask() without a language model: the retrieved passages are the answer."""
    from answer import clean_profile

    results = get_searcher().search(question, books=books, articles=articles, ai=ai, per_doc=2, min_similarity=floors(levels))
    results = results + (outside(question) if outside else [])
    build_sources(results)
    lines = [f"**{r['cite']}** {r['title']}" for r in results if r["group"] != "web"] + [f"{n} web results (not listed)" for n in [sum(r["group"] == "web" for r in results)] if n] or ["No passages were close enough to your question."]
    return {
        "standalone": question, "answer": "*Preview mode: no language model is connected. The sources found for your question:*\n\n"
        + "\n\n".join(f"- {line}" for line in lines),
        "references": "\n\n".join(dict.fromkeys(r["reference"] for r in results)), "cited_docs": [], "n_sources": len(results),
        "retrieved_docs": [r["id"] for r in results if r["group"] != "web"], "quote_problems": [], "usage": {"input": 0, "output": 0}, "profile": clean_profile(profile),
        "retrieved": [
            {"group": r["group"], "id": r["id"], "cite": r["cite"], "title": r["title"], "reference": r["reference"], "similarity": r.get("similarity"),
             "license": (r.get("license") or {}).get("name"), "passages": [{"kind": p["kind"], "text": p["text"], "cite": p["cite"]} for p in r["passages"]]}
            for r in results
        ],
    }


@app.post("/api/chat")
def chat(body: Chat, request: Request) -> StreamingResponse:
    return StreamingResponse(answer_stream(body, request), media_type="application/x-ndjson")


def answer_stream(body: Chat, request: Request) -> Iterator[bytes]:
    ip = client_ip(request)
    who = {"country": country_for(ip, dict(request.headers) if BEHIND_CLOUDFLARE else {}), "visitor": visitor_id(ip)}
    question = body.message.strip()
    sources = {
        "ijcscl": body.ijcscl_level if body.ijcscl else None, "elibrary": body.elibrary_level if body.elibrary else None,
        "ai_papers": body.ai_papers_level if body.ai_papers else None,
        "web": "on" if body.web else None, "papers": "on" if body.papers else None,
        "earlier": body.earlier_level if body.earlier else None,
    }

    def refuse(note: str, message: str, **extra) -> Iterator[bytes]:
        log_event(event="blocked", note=note, question=question, **who, **extra)
        yield event("error", message=message)

    token = request.headers.get("x-session-token", "")
    refused = gate.check_token(token, who["visitor"])
    if refused or body.website:
        yield from refuse(f"gate: {refused or 'honeypot'}", "Your session has expired or could not be verified. Please reload the page and press the agree button again.")
        return
    who["conversation"] = SessionMemory.visit_id(token)  # the log's "conversation" column holds the visit id
    turn = get_memory().turns(token) + 1
    who["turn"] = turn
    if not question:
        return
    if len(question) > MAX_QUESTION_CHARS:
        yield from refuse("question too long", f"Please shorten your question to {MAX_QUESTION_CHARS} characters or fewer.")
        return
    if body.web and not external.web_available():
        body.web = False
    if not (body.ijcscl or body.elibrary or body.ai_papers or body.web or body.papers):
        yield from refuse("no source", "Earlier questions only add context. Please also tick a source." if body.earlier else "Please tick at least one source.")
        return
    blocked = limiter.check(ip)
    if blocked or not global_limit.allow():
        yield from refuse(blocked or "global limit", blocked or "CSCLbot is very busy at the moment. Please try again in a minute.")
        return

    yield event("status", text="Searching…")
    start_time = time.time()
    levels = {"book": body.elibrary_level, "article": body.ijcscl_level, "ai": body.ai_papers_level}
    books, articles, ai = (4 if body.elibrary else 0), (3 if body.ijcscl else 0), (3 if body.ai_papers else 0)
    notes: list[str] = []
    earlier: list[dict] = []
    if body.earlier:
        try:
            earlier = get_memory().earlier(token, question, body.earlier_level)
        except Exception:
            notes.append("Earlier questions were not available for this question.")
    recent = [{"q": i["q"], "a": i["a"]} for i in earlier if i["kind"] == "recent"]
    relevant = [{"q": i["q"], "a": i["a"]} for i in earlier if i["kind"] == "relevant"]

    def outside(standalone: str) -> list[dict]:
        found: list[dict] = []
        if body.web:
            try:
                found += external.search_web(standalone)
            except Exception as exc:
                notes.append("Web search was not used: today's web-search allowance is used up." if "cap" in str(exc) else "Web search was not available for this question.")
        if body.papers:
            try:
                papers, failed = external.search_papers(standalone)
                found += papers
                if failed:
                    notes.append("Some paper sources did not answer: " + ", ".join(failed) + ".")
            except Exception:
                notes.append("Paper search was not available for this question.")
        return found

    try:
        if PREVIEW:
            res = preview_ask(question, body.profile, levels, books, articles, ai, outside)
        else:
            res = ask(question, get_searcher(), books=books, articles=articles, ai=ai, history=recent, profile=body.profile, levels=levels, outside=outside, recalled=relevant)
    except Exception as exc:  # Anthropic errors, missing key, index problems
        log_event(event="error", note=f"{type(exc).__name__}: {exc}"[:300], question=question, seconds=round(time.time() - start_time, 1), **who)
        busy = "RateLimit" in type(exc).__name__
        yield event("error", message="The language model is busy right now. Please try again in a minute." if busy else "Sorry, the answer service is not available right now. Please try again later.")
        return
    try:
        get_memory().remember(token, question, res["answer"])
    except Exception:  # memory is an extra; never fail an answer because of it
        pass
    limiter.record(res["usage"]["input"], res["usage"]["output"])
    seconds = round(time.time() - start_time, 1)
    cost = round(cost_usd(res["usage"]["input"], res["usage"]["output"]), 5)
    searched = res["standalone"] if res["standalone"] != question else ""
    log_event(
        event="answered", answer=res["answer"], retrieved_docs=res["retrieved_docs"], cited_docs=res["cited_docs"], n_passages=res["n_sources"],
        model="preview" if PREVIEW else DEFAULT_MODEL, input_tokens=res["usage"]["input"], output_tokens=res["usage"]["output"],
        est_cost_usd=cost, seconds=seconds, quote_problems=res["quote_problems"], searched_for=searched, question=question, **who,
    )
    log_turn(
        event="answered", policy_version=POLICY_VERSION, sources=sources, profile=res["profile"], question=question, searched_for=searched, answer=res["answer"],
        retrieved=[{"id": r["id"], "group": r["group"], "similarity": r.get("similarity")} for r in res["retrieved"] if r["group"] != "web"], cited_docs=res["cited_docs"],
        quote_problems=res["quote_problems"], model="preview" if PREVIEW else DEFAULT_MODEL, input_tokens=res["usage"]["input"],
        output_tokens=res["usage"]["output"], est_cost_usd=cost, seconds=seconds, n_earlier=len(earlier),
        previous_similarity=next((i["similarity"] for i in reversed(earlier) if i["kind"] == "recent"), None), **who,
    )
    yield event(
        "result", answer=res["answer"], references=res["references"], searched_for=searched, retrieved=res["retrieved"], cited_docs=res["cited_docs"],
        earlier=[{"q": r["q"], "a": r["a"][:240], "kind": r["kind"], "similarity": r["similarity"]} for r in earlier],
        quote_problems=bool(res["quote_problems"]), notes=notes, turn=turn, left=limiter.remaining(ip), sources=sources, profile_used=bool(res["profile"]),
    )
    yield event("done")
