"""Remove documents from an existing search index without rebuilding it (e.g. a duplicate record deleted from documents.csv).

Drops every item of the given document ids from items.jsonl and vectors.npy, renumbers the items and rebuilds the BM25
index over the rest. The page-level keyword index (kw_bm25, kw_pages.jsonl) holds no text, so it cannot be edited here:
rebuild it with src/build_keyword_index.py (it skips documents that are no longer in references.json) and copy the two
kw files to other copies of the index.

Usage: .venv/bin/python src/drop_documents.py DOC_ID [DOC_ID ...] [--index-dir DIR]     (default DIR: data/index)
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import bm25s
import numpy as np
import Stemmer

from index_common import INDEX_DIR


def drop(doc_ids: set[str], index_dir: Path) -> int:
    items = [json.loads(line) for line in (index_dir / "items.jsonl").open(encoding="utf-8")]
    vectors = np.load(index_dir / "vectors.npy")
    keep = [n for n, item in enumerate(items) if item["doc_id"] not in doc_ids]
    removed = len(items) - len(keep)
    if not removed:
        return 0
    items, vectors = [items[n] for n in keep], vectors[keep]
    np.save(index_dir / "vectors.npy", vectors)
    with (index_dir / "items.jsonl").open("w", encoding="utf-8") as f:
        for n, item in enumerate(items):
            f.write(json.dumps({**item, "n": n}, ensure_ascii=False) + "\n")
    stemmer = Stemmer.Stemmer("english")
    bm25 = bm25s.BM25()
    bm25.index(bm25s.tokenize([i["text"] for i in items], stopwords="en", stemmer=stemmer, show_progress=False), show_progress=False)
    bm25.save(str(index_dir / "bm25"))
    return removed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("doc_ids", nargs="+")
    parser.add_argument("--index-dir", type=Path, default=INDEX_DIR)
    args = parser.parse_args()
    print(f"{drop(set(args.doc_ids), args.index_dir)} items removed from {args.index_dir}")


if __name__ == "__main__":
    main()
