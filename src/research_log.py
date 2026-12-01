"""Research log: one JSON line per question in data/logs/conversations.jsonl.

Besides the usage.csv rows (src/usage_log.py) this keeps what a study of how researchers use
CSCLbot needs, in a form that is easy to analyse: the sources and levels chosen, the profile the
visitor typed (pseudonymous; no account, no name is required), the question, the search that was
run, the retrieved and cited documents with their similarity, and the answer. The visitor id is a
salted hash of the network address; the address itself is never stored. Entries older than
RETENTION_MONTHS are to be deleted or anonymised (see the policy in web/about.html);
`prune()` does it. A visitor can ask for the removal of a conversation by its id.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

from usage_log import LOG_DIR

LOG_FILE = LOG_DIR / "conversations.jsonl"
RETENTION_MONTHS = 24
_lock = threading.Lock()


def log_turn(**fields) -> None:
    row = {"timestamp_utc": datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S"), **fields}
    with _lock:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")


def prune(path: Path = LOG_FILE, now: datetime | None = None, remove_conversation: str | None = None) -> int:
    """Drop entries older than the retention period, and all entries of one conversation id on request.
    Returns the number of entries removed."""
    if not path.exists():
        return 0
    cutoff = ((now or datetime.now(UTC)) - timedelta(days=30.44 * RETENTION_MONTHS)).strftime("%Y-%m-%d %H:%M:%S")
    kept, removed = [], 0
    with _lock:
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["timestamp_utc"] < cutoff or (remove_conversation and row.get("conversation") == remove_conversation):
                removed += 1
            else:
                kept.append(line)
        path.write_text("".join(line + "\n" for line in kept), encoding="utf-8")
    return removed


if __name__ == "__main__":
    import sys

    print(f"removed {prune(remove_conversation=sys.argv[1] if len(sys.argv) > 1 else None)} entries from {LOG_FILE}")
