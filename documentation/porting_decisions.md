# CSCLbot with the MYbot interface: decisions to review

Status (1 Dec 2026, end of day): **live** at https://csclbot.gerrystahl.net (image `csclbot:20261203-visits`; branch `mybot-ui` merged into `main`). Turnstile, Papers
search, Web search, AI papers and Earlier questions ("this visit only", see decision 12) are on. Rollback image: `csclbot:20261130-1425` (the Gradio version). The staging app was deleted.
To look at it locally: `CSCLBOT_PREVIEW=1 CSCLBOT_LOG_DIR=/tmp/csclbot-logs .venv/bin/uvicorn server:app --app-dir src --port 7861` (preview mode lists the
retrieved passages instead of calling Claude); with your key, drop `CSCLBOT_PREVIEW` and set `ANTHROPIC_API_KEY`.

## What exists now

| Piece | File |
|---|---|
| Server (FastAPI): `/api/state`, `/api/start` (entry gate), `/api/visit`, `/api/forget`, `/api/chat` | `src/server.py` |
| The page (MYbot layout, six sources with levels, profile dialog, entry dialog, policy pop-up) | `src/web/index.html`, `src/web/about.html` |
| Bot protection and session tokens | `src/gate.py` |
| Research log (JSON Lines, one entry per question; `prune()` for retention and deletion on request) | `src/research_log.py` |
| Search with similarity levels and per-source switches; answers with a profile | `src/search.py`, `src/answer.py` |
| Tests (7) | `tests/test_server.py` |

## Decisions (change any of them)

1. **Entry gate instead of "use signifies consent".** Under the GDPR, consent has to be a clear affirmative act; merely using a site does not count, and
   consent by continued use is the kind regulators reject. The gate is a single dialog with the short information, the full policy and one button,
   **"I agree and continue"** (not pre-ticked, nothing optional to tick). It also serves as the first bot check. Legal bases stated: consent
   (Art. 6(1)(a)) for answering and research, legitimate interest (Art. 6(1)(f)) for security and cost control. *Have your institution check the text.*
2. **Policy pop-up** (`about.html`, also shown inside the entry dialog and under the "About CSCLbot" button): what CSCLbot is, a copyright and hosting
   policy (table by kind of text), what is processed, controller and contact, processors (Azure East US, Anthropic, Cloudflare Turnstile), US transfer,
   retention (24 months), rights, how to ask for removal (by the visit id shown at the bottom of the page), limits and bot protection.
   *Check:* the contact address (gerry@gerrystahl.net), the 24 months, and the wording about transfers.
3. **Profile: not saved anywhere**, not even in the browser. It lives in the open page, is sent with each question, is cleaned (known fields only, plain text,
   length-limited) and given to Claude as information about the person asking, never as an instruction. It is **part of the research log** (pseudonymous)
   because the visitor has agreed at the gate. Fields: name or pseudonym (optional), role, experience with CSCL, interests, focus of this visit.
   Today it only shapes the answers; it does not change what is searched.
4. **Research log:** `conversations.jsonl` beside `usage.csv`: time, visit id (column `conversation`), question number (`turn`), country, visitor hash, the sources and levels, profile, question, the
   search run, retrieved documents with similarity, cited documents, answer, quote check, model, tokens, cost, seconds. No IP address, no cookies.
   `python src/research_log.py [conversation-id]` deletes entries older than 24 months and, if an id is given, that visit.
5. **Bots:** (a) the agree click; (b) Cloudflare Turnstile in the same dialog when `CSCLBOT_TURNSTILE_SITE_KEY` and `CSCLBOT_TURNSTILE_SECRET` are set (free,
   usually invisible; create the widget in the Cloudflare dashboard for csclbot.gerrystahl.net); (c) a signed session token tied to the visitor's address,
   valid 6 hours, required for every question; (d) a hidden honeypot field; (e) questions arriving within 2 seconds of the token are refused;
   (f) a global limit of 20 questions per minute on top of the existing 8 per hour and 30 per day per visitor and the $5 daily spend cap.
   Recommended in addition: a monthly spend limit at Anthropic, and Cloudflare's free proxy in front of the domain (also gives the visitor's country).
6. **Sources (all six now on):** ijCSCL articles, Stahl eLibrary, AI papers, Web search, Papers search and, last in the list, Earlier questions (the panel's order since 2 Dec 2026).
   ijCSCL, eLibrary and AI papers have a level (similarity cut-offs as in MYbot: Strict 0.86, Balanced 0.82, Off none; AI papers 0.85 / 0.80); Web and Papers search have none; Earlier questions: see decision 12.
7. **Web search (built, off until the key is added): Brave Search API** (MYbot's SearXNG scrapes Bing/Google, which a public service must not do). The "100 queries a day, no
   API key" offer is Brave's **MCP server**, not the Search API for a public web application. The Search API costs $5 per 1,000 requests, is prepaid, needs a credit card and gives
   $5 of free credit a month. `src/external.py` calls it only when `BRAVE_API_KEY` is set (`deploy/set_brave.sh` stores the key as an Azure secret), takes at most 5 results,
   and stops at **30 searches a day for all visitors together** (`BRAVE_DAILY_CAP`, counted in `web_budget.json`). Brave's terms: **results are not stored** (the research log
   records only that web search was on; web ids and URLs are filtered out of every log), end users accept the same restrictions (policy text), and "POWERED BY BRAVE" is shown
   with web results. Web and paper results have no Strict/Balanced/Off level and no Haiku relevance scoring (that was MYbot's extra step): Claude is told they are snippets, may not
   quote them, and must say when a claim rests on a web page.
8. **Papers search (built, live):** OpenAlex, ERIC, Crossref and the arXiv API, called in parallel, de-duplicated, at most 8 records (title, authors, year, venue, link, abstract).
   JSTOR and Semantic Scholar are dropped (they only worked through scraped search). A source that fails is skipped and the page says so. Records are cited like other sources,
   as (Author, year), and may not be quoted.
9. **AI papers (built 2 Dec 2026, live):** `public` column in `~/AI/elibrary/references/documents.csv`: `full` (CC BY, CC BY-SA, CC0: 13 papers), `summary` (45: section summaries made tonight
   with qwen2.5:14b, keyword index, reference and link) and `none` (**Heimann's *Sutskever's List*: excluded from CSCLbot completely**). The build already writes CSCLbot's
   `references.json` without `none` documents (865 of 866 documents; verified).
10. **Model:** still Claude Haiku 4.5 for answers; one more Haiku call for the 0-3 scoring when web or papers search are ticked.
11. **Deployment:** the Dockerfile on this branch starts the new server and copies `src/web/`; `requirements-app.txt` adds FastAPI, uvicorn and httpx. Deploy first
    to a separate staging container app (scale to zero), check it with the key, then update `csclbot`. Rollback: one `az containerapp update --image` to the 20261130-1425 image.
12. **Earlier questions, "this visit only" (built 2 Dec 2026, simplified 3 Dec 2026 to visits and questions, no conversations):** the visitor id is a salted hash of the network address, so it is not a person and is not used for memory.
    Instead each browser tab (its signed token, which carries a random nonce) is a *visit* with an in-memory list of its questions and answers
    (`src/recall.py`: at most 60 items, dropped after 2 hours without use, on "Forget earlier questions" or on a restart; never written to disk). With the row ticked (default),
    a new question gets the last 3 questions of the visit always (follow-ups depend on them) plus up to 3 older ones that are relevant (similarity of the new question with the earlier question or with
    question + 700 characters of the answer, whichever is closer; Strict 0.84, Balanced 0.78, Off = best 3), as context only; no extra model call. Unticked, a question stands alone (and no rewrite call is made).
    Every answer lists the earlier questions used, marked recent or relevant with their similarity. Why no conversations: the 8-question cap duplicated the 8-per-hour limit, "New conversation" and "Past chat sessions"
    confused even you, and the model sees the last 3 questions anyway (about 1,000 tokens, a tenth of a cent, even if unrelated). The research log keeps the visit id in its `conversation` column plus the question number and the similarity of each question to the previous one
    (`previous_similarity`, a topic-shift measure). The research log, which keeps everything for you, is not searched. Memory across visits needs accounts (the Studio).
    The policy text says so (version 2026-12-03).

## Still open

- **AI papers (done 2 Dec 2026):** `src/build_ai_index.py` added 1,682 full-text passages (13 papers), 1,379 section summaries and 1,400 keyword pages (45 papers); the row is on, the About page lists 58 documents. Known weak spots: some section summaries describe a reference list (the section split follows the PDF), and a few papers still have `Unknown` authors in `documents.csv` (your review notes there). To refresh after changing papers or summaries: rebuild in MYbot, run `build_ai_index.py`, rebuild the image.
- **Policy wording:** not legal advice; have your institution check it. Change `POLICY_VERSION` when the text changes materially.
- **Anthropic:** set a monthly spend limit in the console (the app's $5 daily cap is the first line of defence).
- **Optional:** Cloudflare proxy in front of the domain (gives the visitor's country); `minReplicas: 1` to remove the 1-2 minute cold start; cleaner titles for web references; collaboration features (a later version).
- **Decisions 7 and 8 above were built as described;** web results have no Strict/Balanced/Off level and no Haiku relevance scoring.
