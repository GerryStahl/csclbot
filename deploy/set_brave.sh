#!/usr/bin/env bash
# Turns web search (Brave Search API) on for a running app, without a new image.
# Usage: deploy/set_brave.sh [APP]      (after `az login`; APP defaults to csclbot, use csclbot-staging to try it first)
# The Brave API key is asked for here, without echo, and stored as a container-app secret; it is never written to a
# file or printed. Get a key at https://brave.com/search/api/ (the Search plan with the monthly free credit).
# The daily cap on web searches (all visitors together) is BRAVE_DAILY_CAP, 30 unless changed below.
set -euo pipefail
APP="${1:-${APP:-csclbot}}"
RG="${RG:-rg-csclbot}"
CAP="${BRAVE_DAILY_CAP:-30}"
export AZURE_CORE_ONLY_SHOW_ERRORS=true PYTHONWARNINGS=ignore
read -rsp "Brave Search API key: " KEY; echo
[ -n "$KEY" ] || { echo "No key entered."; exit 1; }
az containerapp secret set -g "$RG" -n "$APP" --secrets "brave-api-key=$KEY" >/dev/null
az containerapp update -g "$RG" -n "$APP" \
  --set-env-vars "BRAVE_API_KEY=secretref:brave-api-key" "BRAVE_DAILY_CAP=$CAP" \
  --query "properties.latestRevisionName" -o tsv
echo "Web search is on for $APP (at most $CAP searches a day). The 'Web search' row becomes selectable after the app restarts."
