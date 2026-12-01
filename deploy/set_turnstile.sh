#!/usr/bin/env bash
# Turns the Cloudflare Turnstile bot check on for the running app (without a new image).
# Usage: deploy/set_turnstile.sh SITE_KEY      (after `az login`)
# The secret key is asked for here, without echo, and stored as a container-app secret; it is never
# written to a file or printed. Create the widget first in the Cloudflare dashboard (Turnstile ->
# Add widget; hostnames csclbot.gerrystahl.net and the *.azurecontainerapps.io address; mode Managed).
set -euo pipefail
SITE_KEY="${1:?usage: deploy/set_turnstile.sh SITE_KEY}"
RG="${RG:-rg-csclbot}"
APP="${APP:-csclbot}"
export AZURE_CORE_ONLY_SHOW_ERRORS=true PYTHONWARNINGS=ignore
read -rsp "Turnstile secret key: " SECRET; echo
[ -n "$SECRET" ] || { echo "No secret entered."; exit 1; }
az containerapp secret set -g "$RG" -n "$APP" --secrets "turnstile-secret=$SECRET" >/dev/null
az containerapp update -g "$RG" -n "$APP" \
  --set-env-vars "CSCLBOT_TURNSTILE_SITE_KEY=$SITE_KEY" "CSCLBOT_TURNSTILE_SECRET=secretref:turnstile-secret" \
  --query "properties.latestRevisionName" -o tsv
echo "Turnstile is on. Check: open the site in a private window; the entry dialog should finish its check by itself."
