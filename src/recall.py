"""Memory of earlier questions of the same visit ("Earlier questions" in CSCLbot).

A visit is one browser tab: its signed session token. What is remembered: the questions of the visit and their answers,
so that a new question can build on them. Nothing else: it lives only in the memory of the server process, is tied to
the session token, is dropped after TTL seconds without use (and whenever the server restarts) or when the visitor presses
"Forget earlier questions", and is never written to disk. The visitor id (a hash of the network address) is not used, because
one address is not one person. Memory across visits would need accounts.

What a new question gets (when "Earlier questions" is ticked): the last RECENT questions of the visit, always (follow-ups such as
"and how do they support it?" depend on them), plus up to OLDER_TOP older ones that are relevant: cosine similarity between
the new question and each earlier exchange (the better of: the earlier question, or the earlier question + answer), same
e5-base-v2 embeddings as the search, above the level's floor (Strict / Balanced / Off = the best few, however distant).
No extra language-model call.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable

import numpy as np

TTL = 2 * 3600
MAX_SESSIONS = 1000
MAX_ITEMS = 60          # per visit
ANSWER_CHARS = 1200     # how much of an answer is kept and later shown to the model
EMBED_CHARS = 700       # how much of an answer is embedded
RECENT = 3
OLDER_TOP = 3
FLOORS = {"strict": 0.84, "balanced": 0.78, "off": 0.0}  # related follow-ups score 0.80-0.88, unrelated 0.69-0.77 (e5-base-v2)


class SessionMemory:
    def __init__(self, embed: Callable[[str, str], np.ndarray]):
        """`embed(text, kind)` -> normalised vector; kind is "passage" for stored items and "query" for a new question."""
        self.embed = embed
        self.sessions: dict[str, dict] = {}
        self.lock = threading.Lock()

    @staticmethod
    def key(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()[:16]

    @classmethod
    def visit_id(cls, token: str) -> str:
        """The short id shown to the visitor (and logged): the same for every page load of the same session token."""
        return cls.key(token)[:8]

    def _forget(self, now: float) -> None:
        for k in [k for k, s in self.sessions.items() if now - s["last"] > TTL]:
            del self.sessions[k]
        while len(self.sessions) > MAX_SESSIONS:
            del self.sessions[min(self.sessions, key=lambda k: self.sessions[k]["last"])]

    def _session(self, token: str, now: float) -> dict:
        self._forget(now)
        session = self.sessions.setdefault(self.key(token), {"items": [], "turns": 0, "last": now})
        session["last"] = now
        return session

    def turns(self, token: str) -> int:
        """Number of questions answered in this visit (kept when the memory is cleared)."""
        with self.lock:
            session = self.sessions.get(self.key(token))
            return session["turns"] if session else 0

    def remember(self, token: str, question: str, answer: str) -> None:
        vector = self.embed(f"{question} {answer[:EMBED_CHARS]}", "passage")
        question_vector = self.embed(question, "passage")  # a follow-up often matches the earlier question better than the long answer
        with self.lock:
            session = self._session(token, time.time())
            session["turns"] += 1
            session["items"].append({"q": question, "a": answer[:ANSWER_CHARS], "vector": vector, "question_vector": question_vector})
            del session["items"][:-MAX_ITEMS]

    def forget(self, token: str) -> None:
        """Clear the memory of the visit ("Forget earlier questions")."""
        with self.lock:
            session = self.sessions.get(self.key(token))
            if session:
                session["items"].clear()

    def earlier(self, token: str, question: str, level: str = "balanced") -> list[dict]:
        """The earlier questions given to the model: the last RECENT ones (kind "recent", oldest first) preceded by up to
        OLDER_TOP relevant older ones (kind "relevant", with their similarity, most relevant first)."""
        with self.lock:
            self._forget(time.time())
            session = self.sessions.get(self.key(token))
            stored = list(session["items"]) if session else []
        if not stored:
            return []
        query = self.embed(question, "query")

        def similarity(item: dict) -> float:
            return round(float(max(query @ item["vector"], query @ item["question_vector"])), 3)

        recent, older = stored[-RECENT:], stored[:-RECENT]
        scored = sorted(((similarity(i), i) for i in older), key=lambda t: -t[0])
        picked = [{"q": i["q"], "a": i["a"], "kind": "relevant", "similarity": s} for s, i in scored[:OLDER_TOP] if s >= FLOORS[level]]
        return picked + [{"q": i["q"], "a": i["a"], "kind": "recent", "similarity": similarity(i)} for i in recent]
