#!/usr/bin/env bash
# Switches CSCLbot to "behind Cloudflare" mode, AFTER csclbot.gerrystahl.net is proxied by Cloudflare (orange cloud).
#   1. limits the app's ingress to Cloudflare's published address ranges (so nobody can reach the app directly
#      and forge the CF-Connecting-IP / CF-IPCountry headers), and
#   2. sets CSCLBOT_BEHIND_CLOUDFLARE=1, so the app takes the visitor's address and country from those headers
#      (no MaxMind lookup needed).
# Usage: deploy/enable_cloudflare.sh          (after `az login`)
#        deploy/enable_cloudflare.sh off      (removes the restriction and the setting again)
# Run it only when the proxy is already on: afterwards the *.azurecontainerapps.io address stops answering.
set -euo pipefail
export AZURE_CORE_ONLY_SHOW_ERRORS=true PYTHONWARNINGS=ignore
RG="${RG:-rg-csclbot}"; APP="${APP:-csclbot}"

existing() { az containerapp ingress access-restriction list -g "$RG" -n "$APP" --query "[].name" -o tsv; }

if [ "${1:-on}" = "off" ]; then
  for name in $(existing); do az containerapp ingress access-restriction remove -g "$RG" -n "$APP" --rule-name "$name" >/dev/null; done
  az containerapp update -g "$RG" -n "$APP" --remove-env-vars CSCLBOT_BEHIND_CLOUDFLARE --query properties.latestRevisionName -o tsv
  echo "Cloudflare mode is off; the app answers on its own address again."
  exit 0
fi

n=0
for cidr in $(curl -fsS https://www.cloudflare.com/ips-v4) $(curl -fsS https://www.cloudflare.com/ips-v6); do
  n=$((n + 1))
  az containerapp ingress access-restriction set -g "$RG" -n "$APP" --rule-name "cf-$n" --ip-address "$cidr" --action Allow >/dev/null
done
echo "$n Cloudflare ranges allowed."
az containerapp update -g "$RG" -n "$APP" --set-env-vars CSCLBOT_BEHIND_CLOUDFLARE=1 --query properties.latestRevisionName -o tsv
echo "Done. Check https://csclbot.gerrystahl.net in a private window; the log should now show the visitor's country from Cloudflare."
