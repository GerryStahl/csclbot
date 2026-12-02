"""Recall of earlier conversations of the same visit ("Past chat sessions" in CSCLbot).

What is remembered: the questions and answers of the conversations a visitor has started in the same browser tab
(session token), so that a new conversation can build on an earlier one, and so that a long conversation can return to
questions older than the last few that the model sees. Nothing else: it lives only in the memory of
the server process, is tied to the session token, is dropped after TTL seconds without use (and whenever the server
restarts), and is never written to disk. The visitor id (a hash of the network address) is not used, because one
address is not one person. Recall across visits would need accounts.

Relevance: cosine similarity between the new question and each earlier exchange (the better of: the earlier question, or the earlier
question + answer), same e5-base-v2 embeddings as the search; best RECALL_TOP above the level's floor (Strict / Balanced /
Off = the best few, however distant). No extra language-model call.
"""
from __future__ import annotations

import hashlib
import threading
import time
from collections.abc import Callable

import numpy as np

TTL = 2 * 3600
MAX_SESSIONS = 1000
MAX_ITEMS = 60          # per session
ANSWER_CHARS = 700      # how much of an answer is embedded and later shown to the model
RECALL_TOP = 3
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

    def _forget(self, now: float) -> None:
        for k in [k for k, s in self.sessions.items() if now - s["last"] > TTL]:
            del self.sessions[k]
        while len(self.sessions) > MAX_SESSIONS:
            del self.sessions[min(self.sessions, key=lambda k: self.sessions[k]["last"])]

    def remember(self, token: str, conversation: str, question: str, answer: str) -> None:
        text = f"{question} {answer[:ANSWER_CHARS]}"
        vector = self.embed(text, "passage")
        question_vector = self.embed(question, "passage")  # a follow-up often matches the earlier question better than the long answer
        now = time.time()
        with self.lock:
            self._forget(now)
            session = self.sessions.setdefault(self.key(token), {"items": [], "last": now})
            session["last"] = now
            session["items"].append({"conversation": conversation, "q": question, "a": answer[:ANSWER_CHARS], "vector": vector, "question_vector": question_vector})
            del session["items"][:-MAX_ITEMS]

    def recall(self, token: str, conversation: str, question: str, level: str = "balanced", skip_recent: int = 3) -> list[dict]:
        """Earlier exchanges of this session, most relevant first: [{q, a, similarity}]. Those of *other* conversations,
        and those of the current conversation that are older than its last `skip_recent` questions (the latest ones are
        already given to the model as the conversation so far)."""
        with self.lock:
            self._forget(time.time())
            session = self.sessions.get(self.key(token))
            stored = session["items"] if session else []
            current = [i for i in stored if i["conversation"] == conversation]
            older = current[:-skip_recent] if skip_recent else current
            items = [i for i in stored if i["conversation"] != conversation] + older
        if not items:
            return []
        query = self.embed(question, "query")
        scored = sorted(((float(max(query @ i["vector"], query @ i["question_vector"])), i) for i in items), key=lambda t: -t[0])
        return [{"q": i["q"], "a": i["a"], "similarity": round(s, 3)} for s, i in scored[:RECALL_TOP] if s >= FLOORS[level]]
