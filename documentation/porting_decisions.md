# CSCLbot with the MYbot interface: decisions to review

Status (1 Dec 2026): built on the branch `mybot-ui`, **not deployed**. The live site still runs the Gradio version (image `csclbot:20261130-1425`).
To look at it: `CSCLBOT_PREVIEW=1 CSCLBOT_LOG_DIR=/tmp/csclbot-logs .venv/bin/uvicorn server:app --app-dir src --port 7861` (preview mode lists the
retrieved passages instead of calling Claude); with your key, drop `CSCLBOT_PREVIEW` and set `ANTHROPIC_API_KEY`.

## What exists now

| Piece | File |
|---|---|
| Server (FastAPI): `/api/state`, `/api/start` (entry gate), `/api/conversation`, `/api/chat` | `src/server.py` |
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
2. **Policy pop-up** (`about.html`, also shown inside the entry dialog and under "About, copyright and privacy"): what CSCLbot is, a copyright and hosting
   policy (table by kind of text), what is processed, controller and contact, processors (Azure East US, Anthropic, Cloudflare Turnstile), US transfer,
   retention (24 months), rights, how to ask for removal (by the conversation id shown at the bottom of the page), limits and bot protection.
   *Check:* the contact address (gerry@gerrystahl.net), the 24 months, and the wording about transfers.
3. **Profile: not saved anywhere**, not even in the browser. It lives in the open page, is sent with each question, is cleaned (known fields only, plain text,
   length-limited) and given to Claude as information about the person asking, never as an instruction. It is **part of the research log** (pseudonymous)
   because the visitor has agreed at the gate. Fields: name or pseudonym (optional), role, experience with CSCL, interests, focus of this conversation.
   Today it only shapes the answers; it does not change what is searched.
4. **Research log:** `conversations.jsonl` beside `usage.csv`: time, conversation, turn, country, visitor hash, the sources and levels, profile, question, the
   search run, retrieved documents with similarity, cited documents, answer, quote check, model, tokens, cost, seconds. No IP address, no cookies.
   `python src/research_log.py [conversation-id]` deletes entries older than 24 months and, if an id is given, that conversation.
5. **Bots:** (a) the agree click; (b) Cloudflare Turnstile in the same dialog when `CSCLBOT_TURNSTILE_SITE_KEY` and `CSCLBOT_TURNSTILE_SECRET` are set (free,
   usually invisible; create the widget in the Cloudflare dashboard for csclbot.gerrystahl.net); (c) a signed session token tied to the visitor's address,
   valid 6 hours, required for every question; (d) a hidden honeypot field; (e) questions arriving within 2 seconds of the token are refused;
   (f) a global limit of 20 questions per minute on top of the existing 8 per hour and 30 per day per visitor and the $5 daily spend cap.
   Recommended in addition: a monthly spend limit at Anthropic, and Cloudflare's free proxy in front of the domain (also gives the visitor's country).
6. **Sources in this release:** ijCSCL articles and Stahl eLibrary, each with a level (similarity cut-offs as in MYbot: Strict 0.86, Balanced 0.82, Off none).
   The other four rows are shown but disabled ("soon"), so you can see the final layout. Past chat sessions will stay unavailable online (nothing is saved).
7. **Web search (not built yet): Brave Search API** (MYbot's SearXNG scrapes Bing/Google, which a public service must not do). Checked on Brave's site on 1 Dec 2026:
   the "100 queries a day, no API key" offer is for Brave's **MCP server** (prototyping inside an agent), not for a public web application. The **Search API** costs $5 per
   1,000 requests, is **prepaid** (spending cannot exceed what is loaded), needs a credit card, and gives **$5 of free credit every month** (about 1,000 searches, about
   33 a day). Plan: a daily cap of 30 web searches at first (inside the free credit), raised only if needed. Results are links, titles and snippets, scored 0-3 by Claude
   Haiku for the level; only after the Turnstile check. Brave's terms (updated 1 Sep 2026) require that **results are not stored or cached** beyond the request (so the research log
   records only that a web search was made, and its result count), that **end users agree to similar restrictions** (added to the policy text, covered by the agree click),
   no use of results to train AI models, and optionally "POWERED BY BRAVE" attribution. The API key goes in as an Azure secret.
8. **Papers search (not built yet):** OpenAlex, ERIC and Crossref called directly (free; OpenAlex and Crossref ask for a contact e-mail in the request), plus the
   arXiv API; Semantic Scholar if you obtain a key. JSTOR is dropped (it only worked through scraped web search). Abstracts only where the service allows reuse.
9. **AI papers (next):** `public` column in `~/AI/elibrary/references/documents.csv`: `full` (CC BY, CC BY-SA, CC0: 13 papers), `summary` (45: section summaries made tonight
   with qwen2.5:14b, keyword index, reference and link) and `none` (**Heimann's *Sutskever's List*: excluded from CSCLbot completely**). The build already writes CSCLbot's
   `references.json` without `none` documents (865 of 866 documents; verified).
10. **Model:** still Claude Haiku 4.5 for answers; one more Haiku call for the 0-3 scoring when web or papers search are ticked.
11. **Deployment:** the Dockerfile on this branch starts the new server and copies `src/web/`; `requirements-app.txt` adds FastAPI, uvicorn and httpx. Deploy first
    to a separate staging container app (scale to zero), check it with the key, then update `csclbot`. Rollback: one `az containerapp update --image` to the 20261130-1425 image.

## Still open for you

Contact address and retention period; whether the bot check (Turnstile) should be on from the first release; the Brave Search budget; the wording of the gate and
the policy; whether the live site should keep the Gradio page at a second address for a while.
