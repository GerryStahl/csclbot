"""Outside sources for the hosted CSCLbot: web search (Brave Search API) and scholarly papers.

Both return "results" in the same shape as search.py, so answer.py numbers them [S#] with the ijCSCL and
eLibrary passages and the same citation machinery applies.

- Web search: Brave Search API, key in BRAVE_API_KEY (without it the source is off). Brave's terms do not
  allow storing results, so nothing from a web result is logged or cached; only a daily count is kept
  (BRAVE_DAILY_CAP, default 30, in LOG_DIR/web_budget.json).
- Papers: citation data and abstracts from OpenAlex, ERIC, Crossref and arXiv (open metadata, no key needed;
  OPENALEX_API_KEY is optional). The papers themselves are never fetched.
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from itertools import zip_longest
from urllib.parse import urlparse

import httpx

from usage_log import LOG_DIR

BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_DAILY_CAP = int(os.environ.get("BRAVE_DAILY_CAP", "30"))
BUDGET_FILE = LOG_DIR / "web_budget.json"
OPENALEX_URL = "https://api.openalex.org/works"
OPENALEX_FIELDS = "id,doi,display_name,publication_year,authorships,primary_location,open_access,abstract_inverted_index,type"
ERIC_URL = "https://api.ies.ed.gov/eric/"
CROSSREF_URL = "https://api.crossref.org/works"
ARXIV_URL = "https://export.arxiv.org/api/query"
USER_AGENT = "CSCLbot/1.0 (research assistant; mailto:gerry@gerrystahl.net)"
TIMEOUT = 15
SNIPPET_CHARS = 400
ABSTRACT_CHARS = 600
MAX_PAPERS = 8
STOP = set("a an and are as at be by can did do does for from how in is it of on or that the their there this to was what when where which who why with".split())

budget_lock = threading.Lock()


def web_available() -> bool:
    return bool(os.environ.get("BRAVE_API_KEY"))


def clean(text: str, limit: int = SNIPPET_CHARS) -> str:
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", "", text or "")).split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " …"


def take_web_budget() -> bool:
    """Count one Brave request against today's cap; False if the cap is used up."""
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    with budget_lock:
        try:
            data = json.loads(BUDGET_FILE.read_text())
        except (FileNotFoundError, ValueError):
            data = {}
        if data.get("date") != today:
            data = {"date": today, "count": 0}
        if data["count"] >= BRAVE_DAILY_CAP:
            return False
        data["count"] += 1
        BUDGET_FILE.parent.mkdir(parents=True, exist_ok=True)
        BUDGET_FILE.write_text(json.dumps(data))
    return True


def _surname(name: str) -> str:
    return name.split(",")[0].strip() if "," in name else name.split()[-1]


def _apa_name(name: str) -> str:
    if "," in name:
        surname, _, given = name.partition(",")
    else:
        *given_parts, surname = name.split()
        given = " ".join(given_parts)
    initials = " ".join(f"{part[0]}." for part in re.split(r"[\s.]+", given.strip()) if part)
    return f"{surname.strip()}, {initials}".strip(", ")


def cite_short(authors: list[str], year: int | None, title: str) -> str:
    """'Stahl, 2006' / 'Stahl & Koschmann, 2006' / 'Stahl et al., 2006'; without authors a short title."""
    when = str(year) if year else "n.d."
    names = [_surname(a) for a in authors]
    if not names:
        words = title.split()
        return f'"{" ".join(words[:5]) + ("…" if len(words) > 5 else "") or "Untitled"}", {when}'
    who = names[0] if len(names) == 1 else f"{names[0]} & {names[1]}" if len(names) == 2 else f"{names[0]} et al."
    return f"{who}, {when}"


def paper_reference(authors: list[str], year: int | None, title: str, venue: str, url: str) -> str:
    names = [_apa_name(a) for a in authors]
    when = year or "n.d."
    title = " ".join(title.split()).rstrip(". …")
    if not names:
        head = f"{title} ({when})."
    else:
        who = f"{names[0]}, et al." if len(names) > 3 else ", ".join(names[:-1]) + f", & {names[-1]}" if len(names) > 1 else names[0]
        head = f"{who} ({when}). {title}."
    return " ".join(p for p in (head, venue + "." if venue else "", url) if p)


def result(group: str, key: str, title: str, cite: str, reference: str, kind: str, text: str, url: str, source: str) -> dict:
    return {
        "id": f"{group}:{key}", "type": group, "group": group, "score": 0.0, "cite": f"({cite})", "cite_short": cite, "title": title,
        "reference": reference, "license": None, "pages": None, "snippets": [text], "also": [], "url": url, "source": source,
        "passages": [{"kind": kind, "text": text, "cite": f"({cite})", "pages": None}],
    }


# --- web ---------------------------------------------------------------------------------------------------------

def search_web(query: str, limit: int = 5) -> list[dict]:
    """Brave results as source results. Raises if the key is missing, the cap is used up or Brave fails."""
    if not web_available():
        raise RuntimeError("web search is not configured")
    if not take_web_budget():
        raise RuntimeError("web search daily cap reached")
    response = httpx.get(
        BRAVE_URL, params={"q": query[:400], "count": limit, "safesearch": "moderate", "text_decorations": "false"},
        headers={"X-Subscription-Token": os.environ["BRAVE_API_KEY"], "Accept": "application/json"}, timeout=TIMEOUT,
    )
    response.raise_for_status()
    out = []
    for item in response.json().get("web", {}).get("results", [])[:limit]:
        url = item.get("url", "")
        site = urlparse(url).netloc.removeprefix("www.") or "web"
        title = clean(item.get("title", ""), 150) or url
        snippet = clean(item.get("description", ""))
        if not url or not snippet:
            continue
        out.append(result("web", url, title, f"{site}, n.d.", f"{site}. (n.d.). {title}. {url}", "web", snippet, url, "Brave Search"))
    return out


# --- papers ------------------------------------------------------------------------------------------------------

def paper(source: str, key: str, title: str, authors: list[str], year: int | None, venue: str, url: str, abstract: str) -> dict:
    title = clean(title or "", 300) or "(untitled)"
    text = f"{title}. {abstract}".strip() if abstract else f"{title}. (No abstract available.)"
    out = result("paper", key, title, cite_short(authors, year, title), paper_reference(authors, year, title, venue, url), "paper", text, url, source)
    out["year"] = year
    return out


def _abstract(inverted: dict | None) -> str:
    if not inverted:
        return ""
    words = sorted((pos, word) for word, positions in inverted.items() for pos in positions)
    return clean(" ".join(w for _, w in words), ABSTRACT_CHARS)


def _openalex(query: str, limit: int) -> list[dict]:
    params = {"per-page": limit, "select": OPENALEX_FIELDS}
    if key := os.environ.get("OPENALEX_API_KEY"):
        params["api_key"] = key
    r = httpx.get(OPENALEX_URL, params={**params, "search.semantic": query[:400]}, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    if r.is_error:
        r = httpx.get(OPENALEX_URL, params={**params, "search": query}, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    out = []
    for w in r.json()["results"]:
        loc = w.get("primary_location") or {}
        url = w.get("doi") or (w.get("open_access") or {}).get("oa_url") or w["id"]
        out.append(paper("OpenAlex", w.get("doi") or w["id"], w.get("display_name"), [a["author"]["display_name"] for a in w.get("authorships", [])],
                         w.get("publication_year"), (loc.get("source") or {}).get("display_name") or "", url, _abstract(w.get("abstract_inverted_index"))))
    return out


def _eric(query: str, limit: int) -> list[dict]:
    r = httpx.get(ERIC_URL, params={"search": query, "format": "json", "rows": limit, "fields": "id,title,author,publicationdateyear,source,description"}, timeout=TIMEOUT)
    r.raise_for_status()
    return [
        paper("ERIC", d["id"], d.get("title"), d.get("author", []), d.get("publicationdateyear"), d.get("source", ""), f"https://eric.ed.gov/?id={d['id']}", clean(d.get("description", ""), ABSTRACT_CHARS))
        for d in r.json()["response"]["docs"]
    ]


def _crossref(query: str, limit: int) -> list[dict]:
    r = httpx.get(CROSSREF_URL, params={"query.bibliographic": query[:300], "rows": limit, "select": "DOI,title,author,issued,published,created,container-title,abstract"}, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    out = []
    for w in r.json()["message"]["items"]:
        names = [f"{a.get('given', '')} {a.get('family', '')}".strip() for a in w.get("author", []) if a.get("family")]
        parts = next((w[k]["date-parts"][0] for k in ("issued", "published", "created") if w.get(k, {}).get("date-parts", [[None]])[0][:1] not in ([], [None])), [None])
        out.append(paper("Crossref", w["DOI"], (w.get("title") or [""])[0], names, parts[0], (w.get("container-title") or [""])[0], f"https://doi.org/{w['DOI']}", clean(w.get("abstract", ""), ABSTRACT_CHARS)))
    return out


def _arxiv(query: str, limit: int) -> list[dict]:
    words = [w for w in re.findall(r"[A-Za-z][A-Za-z-]+", query.lower()) if w not in STOP][:8]
    if not words:
        return []
    r = httpx.get(ARXIV_URL, params={"search_query": " AND ".join(f"all:{w}" for w in words), "max_results": limit}, timeout=TIMEOUT, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    ns = {"a": "http://www.w3.org/2005/Atom"}
    out = []
    for e in ET.fromstring(r.text).findall("a:entry", ns):
        url = e.findtext("a:id", "", ns)
        names = [n.findtext("a:name", "", ns) for n in e.findall("a:author", ns)]
        year = int(e.findtext("a:published", "0000", ns)[:4]) or None
        out.append(paper("arXiv", url, e.findtext("a:title", "", ns), names, year, "arXiv", url, clean(e.findtext("a:summary", "", ns), ABSTRACT_CHARS)))
    return out


def _key(r: dict) -> str:
    return re.sub(r"\W+", "", r["title"].lower())


def search_papers(query: str) -> tuple[list[dict], list[str]]:
    """Merged, de-duplicated paper results (sources interleaved) and the names of sources that failed."""
    sources = {"OpenAlex": (_openalex, 5), "ERIC": (_eric, 3), "Crossref": (_crossref, 4), "arXiv": (_arxiv, 3)}
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        futures = {name: pool.submit(fn, query, n) for name, (fn, n) in sources.items()}
        outcomes, failed, first = [], [], None
        for name, future in futures.items():
            try:
                outcomes.append(future.result())
            except Exception as error:
                outcomes.append([])
                failed.append(name)
                first = first or error
    if len(failed) == len(sources):
        raise ConnectionError(f"Paper search failed: {first}")
    merged, seen = [], set()
    for batch in zip_longest(*outcomes):
        for r in batch:
            if r is not None and _key(r) not in seen and r["title"] != "(untitled)":
                seen.add(_key(r))
                merged.append(r)
    return merged[:MAX_PAPERS], failed
