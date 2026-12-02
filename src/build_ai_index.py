"""Add the AI papers to the csclbot index, only as far as their licence allows (references.json `public`).

  full     (CC BY / CC BY-SA / CC0 papers)  full-text passages with PDF page numbers, as for the open-access
                                            ijCSCL articles (kind "chunk", licence shown with the reference)
  summary  (all other papers)               section summaries written once by a local model (kind "section_summary",
                                            never quoted) and a page-level keyword index with no text
                                            (data/index/kw_ai_bm25, kw_ai_pages.jsonl)
  none     (e.g. a book licensed for private use)  not in references.json, so not here

Inputs come from the MYbot project, where the papers are read and summarized (read-only):
  ../mybot/data/library/papers/{items.jsonl,vectors.npy,docs.json}   passages and their e5-base-v2 vectors
  ../mybot/data/papers/summaries.jsonl                               section summaries (scripts/summarize_papers.py)
  ../mybot/data/papers/*.pdf                                         for the keyword index
Run after build_index.py (it rewrites data/index/items.jsonl, vectors.npy and bm25/ with the AI items appended;
running it again first removes the previous AI items). Run: .venv/bin/python src/build_ai_index.py
"""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")

import bm25s
import fitz  # PyMuPDF
import numpy as np
import Stemmer

from build_keyword_index import body_pages
from index_common import INDEX_DIR, MODEL_NAME, PASSAGE_PREFIX

ROOT = Path(__file__).resolve().parent.parent
MYBOT = ROOT.parent / "mybot" / "data"
REFS = ROOT / "data" / "references.json"


def main() -> None:
    from sentence_transformers import SentenceTransformer

    refs = {d["id"]: d for d in json.loads(REFS.read_text(encoding="utf-8"))["documents"] if d["id"].startswith("ai:")}
    full = {i for i, d in refs.items() if d.get("public") == "full"}
    summary = {i for i, d in refs.items() if d.get("public") == "summary"}
    print(f"{len(full)} papers in full text, {len(summary)} as summaries")

    items = [json.loads(line) for line in (INDEX_DIR / "items.jsonl").open(encoding="utf-8")]
    vectors = np.load(INDEX_DIR / "vectors.npy")
    keep = [n for n, i in enumerate(items) if not i["doc_id"].startswith("ai:")]
    items, vectors = [items[n] for n in keep], vectors[keep]

    lib = [json.loads(line) for line in (MYBOT / "library" / "papers" / "items.jsonl").open(encoding="utf-8")]
    lib_vectors = np.load(MYBOT / "library" / "papers" / "vectors.npy")
    assert len(lib) == len(lib_vectors)
    chunk_rows = [n for n, i in enumerate(lib) if i["doc_id"] in full]
    new_items = [
        {"kind": "chunk", "doc_id": lib[n]["doc_id"], "page": lib[n]["page"], "page_end": lib[n]["page_end"], "text": lib[n]["text"], "license": (refs[lib[n]["doc_id"]].get("license") or {}).get("name")}
        for n in chunk_rows
    ]
    new_vectors = [lib_vectors[chunk_rows]]
    print(f"{len(chunk_rows)} full-text passages")

    sections = [json.loads(line) for line in (MYBOT / "papers" / "summaries.jsonl").open(encoding="utf-8")]
    sections = [s for s in sections if s["doc_id"] in summary and s["summary"].strip()]
    texts = []
    for s in sections:
        head = refs[s["doc_id"]]["title"] + ("" if not s["section"] else f". {s['section']}")
        texts.append(f"{head}. {s['summary'].strip()}")
        new_items.append({"kind": "section_summary", "doc_id": s["doc_id"], "page": s["page"], "page_end": s["page_end"], "text": texts[-1]})
    model = SentenceTransformer(MODEL_NAME)
    new_vectors.append(model.encode([PASSAGE_PREFIX + t for t in texts], normalize_embeddings=True, batch_size=32, show_progress_bar=False))
    print(f"{len(sections)} section summaries")

    items += new_items
    vectors = np.vstack([vectors, *new_vectors]).astype("float32")
    assert len(items) == len(vectors)
    np.save(INDEX_DIR / "vectors.npy", vectors)
    with (INDEX_DIR / "items.jsonl").open("w", encoding="utf-8") as f:
        for n, item in enumerate(items):
            f.write(json.dumps({"n": n, **item}, ensure_ascii=False) + "\n")
    stemmer = Stemmer.Stemmer("english")
    bm25 = bm25s.BM25()
    bm25.index(bm25s.tokenize([i["text"] for i in items], stopwords="en", stemmer=stemmer, show_progress=False), show_progress=False)
    bm25.save(str(INDEX_DIR / "bm25"))

    # keyword index of the summary-only papers: which words occur on which page, never the text
    docs = json.loads((MYBOT / "library" / "papers" / "docs.json").read_text(encoding="utf-8"))
    pages, page_texts = [], []
    for doc_id in sorted(summary):
        pdf = fitz.open(MYBOT / "papers" / docs[doc_id]["file"])
        for number, text in enumerate(body_pages(pdf), 1):
            if len(text.split()) >= 20:
                pages.append({"doc_id": doc_id, "page": number})
                page_texts.append(text)
    kw = bm25s.BM25()
    kw.index(bm25s.tokenize(page_texts, stopwords="en", stemmer=stemmer, show_progress=False), show_progress=False)
    kw.save(str(INDEX_DIR / "kw_ai_bm25"))  # no corpus argument: the page text is not saved
    with (INDEX_DIR / "kw_ai_pages.jsonl").open("w", encoding="utf-8") as f:
        for n, p in enumerate(pages):
            f.write(json.dumps({"n": n, **p}) + "\n")
    print(f"index: {len(items)} items; keyword index: {len(pages)} pages of {len({p['doc_id'] for p in pages})} papers")


if __name__ == "__main__":
    main()
