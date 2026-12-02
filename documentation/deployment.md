# Deployment plan: CSCLbot on Azure Container Apps

**Status: deployed on 5 Nov 2026; the MYbot-style interface went live on 1 Dec 2026**, current image `csclbot:20261202-recall3` (earlier images: `20261130-1425` = the previous Gradio version, the one to roll back to; `20261110-1407`; `20261108-1326`). Address https://csclbot.bravemeadow-0908f7d2.eastus.azurecontainerapps.io (subscription "Azure subscription 1", resource group `rg-csclbot`, region eastus, scale to zero, one replica at most). Registry `acrcsclbotgs7k2`, storage account `stcsclbotgs7k2` (file share `state`), environment `cae-csclbot`, app `csclbot`. The image is built in the cloud and the country in the log comes from the bundled GeoLite2 database. The public address is **https://csclbot.gerrystahl.net** (bound 5 Nov 2026; free Azure-managed certificate, issued by DigiCert/GeoTrust, valid to May 2027 and renewed automatically as long as the DNS records stay). DNS at DreamHost:

| Type | Name | Value |
|---|---|---|
| CNAME | `csclbot` | `csclbot.bravemeadow-0908f7d2.eastus.azurecontainerapps.io` |
| TXT | `asuid.csclbot` | `F4608CE6E46A699A07B740A8E15831B22433972CA49E5350003F8D0D401DBB27` |

## What will run

One container, built in Azure from the [Dockerfile](../Dockerfile), serving the CSCLbot page (FastAPI, `src/server.py`; the Gradio app `src/app.py` is for local use only) over HTTPS. Endpoints: `/` (page), `/about`, `/api/state`, `/api/start` (agree + Turnstile), `/api/conversation`, `/api/chat`:

- Python 3.12, CPU-only PyTorch, the `e5-base-v2` embedding model baked into the image (no download at run time).
- The search index (83 MB: 18,239 items, with the text of Gerry's book chunks and the short article summaries) and `references.json`. No article text, no PDFs.
- Azure secrets (never in the image or the repo): `anthropic-api-key`, `hash-salt`, `turnstile-secret` (Cloudflare Turnstile, site key in `CSCLBOT_TURNSTILE_SITE_KEY`) and `brave-api-key` (web search; without it the Web search row stays "soon").
- A persistent Azure Files share mounted at `/mnt/state` for the usage log (`logs/usage.csv`), the research log (`logs/conversations.jsonl`, 24-month retention), the web-search counter (`logs/web_budget.json`) and the daily spend counter (`usage.json`), so they survive restarts and new versions.
- Exactly one replica at most: rate limits are kept in memory per process, and one writer keeps the CSV intact.

## Azure resources that would be created (one resource group, `rg-csclbot`)

| Resource | Purpose |
|---|---|
| Container Registry (Basic) | stores the built image; `az acr build` builds it in the cloud |
| Log Analytics workspace | platform and console logs |
| Container Apps environment + the container app | runs the page; public HTTPS address `https://csclbot.<random>.<region>.azurecontainerapps.io` |
| Storage account + file share `state` | usage log and spend counter |

Deleting everything later is one command: `az group delete -n rg-csclbot`.

## Decisions made (5 Nov 2026)

- Region **eastus**; **scale to zero** (`MIN_REPLICAS=0`); country from **MaxMind GeoLite2** (Gerry registers a free account and saves the database as `data/GeoLite2-Country.mmdb`).
- Still open: subscription, custom web address, and the backstop spending limit at Anthropic (items 1, 4 and 5 below).

## Decisions needed from Gerry

1. **Subscription and region.** I cannot see your Azure account. Install the Azure CLI (`brew install azure-cli`), run `az login`, and tell me which subscription to use. The draft assumes `eastus`.
2. **Scale to zero or always on.** Scale to zero costs almost nothing when nobody is using it, but the first visitor after an idle period waits about a minute while the model loads. Always on (`MIN_REPLICAS=1`) answers immediately but is billed all month.
3. **Country in the log.** Azure Container Apps does **not** add the visitor's country. Options: (a) a free MaxMind GeoLite2 Country database, which needs a free MaxMind account (recommended; the app already reads it from `data/GeoLite2-Country.mmdb`); (b) put Cloudflare or Azure Front Door in front, which can supply the country but adds cost and setup; (c) skip it, and the log says `unknown`.
4. **Web address.** The default Azure address is long. A custom address such as `csclbot.gerrystahl.net` is possible if you can add a DNS record for gerrystahl.net; Azure can issue the certificate. This can be added after the first deployment.
5. **Backstop spending limit at Anthropic.** In the Anthropic console, set a monthly spend limit on the key. The app's own $5/day cap is the first line of defence; this is the second.

## Where the usage log will be

The cloud app writes the Excel-readable log inside Azure, **not** into your project folder. `deploy/fetch_logs.sh` downloads `usage.csv` into `data/logs/` on your machine; then `src/usage_report.py` (or Excel) works as it does locally. You can run it whenever you want a fresh copy.

## Steps (after the decisions)

1. Install the Azure CLI and log in.
2. Optionally save the MaxMind database as `data/GeoLite2-Country.mmdb` (git-ignored; the image is private, as the MaxMind license requires).
3. Review `deploy/deploy.sh` and `deploy/containerapp.yaml` together with me.
4. Run `deploy/deploy.sh` with `SUBSCRIPTION`, `SUFFIX` and `ANTHROPIC_API_KEY` set. I run it step by step so any error can be fixed as it occurs.
5. Test the live address (a question, a blocked question, the notice, the log file), then put the URL into the paper.

## Rebuilding the index before an update

After changing the index (`src/build_index.py`, `src/build_keyword_index.py`), rebuild the image so that `data/index/` is copied in, then update the app as below.

## Updating, stopping, deleting

- **New version:** `az acr build -r <acr> -t csclbot:<tag> .`, then `az containerapp update -g rg-csclbot -n csclbot --image <acr>.azurecr.io/csclbot:<tag>`.
- **Emergency stop:** `az containerapp update -g rg-csclbot -n csclbot --min-replicas 0 --max-replicas 0` (or delete the key at Anthropic).
- **Delete everything:** `az group delete -n rg-csclbot`.

## Operations (since 1 Dec 2026)

- **Update:** `az acr build -r acrcsclbotgs7k2 -t csclbot:<tag> .`, then `az containerapp update -g rg-csclbot -n csclbot --image acrcsclbotgs7k2.azurecr.io/csclbot:<tag>`. The first visit after an update or idle period takes 1-2 minutes (the embedding model loads).
- **Turnstile:** `deploy/set_turnstile.sh SITE_KEY` (asks for the secret; the hostname `csclbot.gerrystahl.net` must be listed in the Cloudflare widget).
- **Web search:** `deploy/set_brave.sh` (asks for the Brave key and stores it as the secret `brave-api-key`; cap 30 a day).
- **Logs:** `deploy/fetch_logs.sh` downloads `usage.csv` and `conversations.jsonl` to `data/logs/`. To delete one conversation (a data-subject request), remove its rows from both files on the share (`logs/`), for example with `research_log.prune(path, remove_conversation=ID)` on a downloaded copy, and upload them again.
- **Staging:** `deploy/stage.sh` creates a throw-away second app `csclbot-staging` (own log folder, $2 daily cap); the one used for the 1 Dec 2026 release was deleted afterwards. Delete with `az containerapp delete -g rg-csclbot -n csclbot-staging --yes` and remove `staging/` on the share.
- **Rollback to the Gradio version:** `az containerapp update -g rg-csclbot -n csclbot --image acrcsclbotgs7k2.azurecr.io/csclbot:20261130-1425` (its environment variables are not needed; the Turnstile and Brave variables are ignored).
- **Policy text:** `src/web/about.html` (version in `src/server.py`, `POLICY_VERSION`). Change the version when the text changes materially.

## Cloudflare proxy (optional; code ready, not switched on)

Purpose: the visitor's country comes from Cloudflare's `CF-IPCountry` header instead of the bundled MaxMind GeoLite2 file (which needs a MaxMind account and
regular updates), and Cloudflare adds DDoS protection and hides the Azure address. The app trusts the Cloudflare headers **only** when `CSCLBOT_BEHIND_CLOUDFLARE=1`
(otherwise anybody could forge them); `deploy/enable_cloudflare.sh` sets that and limits the app's ingress to Cloudflare's address ranges.

What it needs (decisions and clicks on your side, about an hour):

1. **Cloudflare needs the whole domain's DNS** (the free plan has no per-subdomain setup). `gerrystahl.net` is now served by DreamHost (website and e-mail), so
   in Cloudflare: *Add a site* `gerrystahl.net` (Free plan); check that its automatic import of the DNS records is complete (compare with the DreamHost DNS page:
   A for `@`/`www`, **MX** `mx1/mx2.dreamhost.com`, the **TXT** records for SPF and DKIM, `asuid.csclbot`); keep every mail and website record **DNS only** (grey cloud);
   only `csclbot` is proxied (orange cloud).
2. Change the nameservers at the registrar (DreamHost, Domains, Manage Domains, DNS) to the two Cloudflare ones. Mail and website keep working as long as the records match.
3. Cloudflare: SSL/TLS mode **Full (strict)**. Azure's certificate for `csclbot.gerrystahl.net` is accepted as it is.
   **Certificate renewal:** Azure renews its free certificate by checking that the CNAME points at the app; a proxied CNAME hides that. Either switch the `csclbot` record to grey
   (DNS only) for a day shortly before the certificate expires (May 2027), or upload a free Cloudflare Origin Certificate to the container app (valid for 15 years) and use it instead.
4. When `https://csclbot.gerrystahl.net` works through the proxy (orange cloud): `deploy/enable_cloudflare.sh`. Afterwards the `*.azurecontainerapps.io` address no longer answers.
   `deploy/enable_cloudflare.sh off` undoes it.
5. In Cloudflare, Turnstile keeps working unchanged; optional extras on the free plan: Security level, a rate-limit rule on `/api/chat`.

Not necessary for the app to work: the MaxMind route (bundled `GeoLite2-Country.mmdb`) stays as the fallback when the header is absent.

## Safeguards

- HTTPS only; secrets stored as Azure secrets; the container runs as a non-root user.
- Entry: "I agree and continue" (GDPR consent), Cloudflare Turnstile, a signed 6-hour session token bound to the visitor, a honeypot field and a 2-second minimum before a question; globally 20 questions a minute.
- Per visitor: 8 questions per hour and 30 per day; over-long questions refused; conversations end after 8 questions.
- Web search: at most 30 Brave searches a day for everybody together (`BRAVE_DAILY_CAP`); Brave results are never logged.
- Daily spend cap ($5 by default, `CSCLBOT_DAILY_SPEND_CAP_USD`), kept on the persistent share so a restart does not reset it.
- The visitor's address is taken from the entry the Azure proxy appended to `X-Forwarded-For` (`CSCLBOT_PROXY_HOPS=1`), so a visitor cannot dodge the limit by forging the header. The address is stored only as a salted hash.

## Cost (to check, not a quote)

Container Apps bills per second of CPU and memory with monthly free allowances, and a container that is scaled to zero costs almost nothing. An always-on 1 vCPU / 2 GiB container will cost more, on the order of tens of dollars a month. The registry (Basic), the storage account and log ingestion add a few dollars a month at this scale. Please check the Azure pricing calculator for your region before deciding on always-on. The Anthropic cost is separate: about a cent per question at Haiku's rates.

## Verified on first deployment

- The cloud build works (3.5 minutes), including the optional MaxMind copy line. A live question was answered in about 6 seconds; the usage log and spend counter persist on the Azure share; the country was recorded.
- `deploy.sh` needed fixes on the first run: register the Container Registry and Storage providers, name the resource group when creating the share. `fetch_logs.sh` needed the storage key instead of OAuth.

## Verified on 1 Dec 2026 (live)

- Turnstile passes on csclbot.gerrystahl.net; questions with ijCSCL, eLibrary, Papers search and Web search return cited answers (about 10 s after the cold start); web results are absent from both logs; the page and About pop-up render at desktop and narrow widths.
- `tests/test_server.py` (10 tests) covers the gate, limits, logging, citations of outside sources and the web budget.

## Not yet verified

- Scale-to-zero resets the in-memory per-visitor and global counters (the spend counter and web-search counter persist).
- Always-on (`minReplicas: 1`) would remove the cold start; not needed so far.
