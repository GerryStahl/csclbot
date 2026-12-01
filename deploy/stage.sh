#!/usr/bin/env bash
# Creates (or updates) a STAGING copy of CSCLbot, "csclbot-staging", next to the live app. The live app,
# its address and its logs are not touched. Staging has its own address, its own log folder on the shared
# state volume (staging/) and a lower daily spend cap.
#
# Usage: deploy/stage.sh TURNSTILE_SITE_KEY [IMAGE_TAG]       (after `az login`)
#   IMAGE_TAG defaults to 20261201-stg (built with `az acr build -r acrcsclbotgs7k2 -t csclbot:TAG .`)
# It asks for the Turnstile secret key without echo. The Anthropic key is taken from ANTHROPIC_API_KEY if that is
# set, otherwise copied from the live app's secret; nothing is printed or written to a file.
# The Turnstile widget must allow the staging address (see the last line it prints).
set -euo pipefail
set +x
umask 077
export AZURE_CORE_ONLY_SHOW_ERRORS=true PYTHONWARNINGS=ignore
RENDERED="$(mktemp)"; trap 'rm -f "$RENDERED"' EXIT

SITE_KEY="${1:?usage: deploy/stage.sh TURNSTILE_SITE_KEY [IMAGE_TAG]}"
TAG="${2:-20261201-stg}"
RG="${RG:-rg-csclbot}"; ACR="${ACR:-acrcsclbotgs7k2}"; ENV_NAME="${ENV_NAME:-cae-csclbot}"; LIVE_APP="${LIVE_APP:-csclbot}"

read -rsp "Turnstile secret key: " TURNSTILE_SECRET; echo
[ -n "$TURNSTILE_SECRET" ] || { echo "No secret entered."; exit 1; }
if [ -z "${ANTHROPIC_API_KEY:-}" ]; then
  ANTHROPIC_API_KEY=$(az containerapp secret show -g "$RG" -n "$LIVE_APP" --secret-name anthropic-api-key --query value -o tsv)
fi

export LOCATION=$(az containerapp env show -g "$RG" -n "$ENV_NAME" --query location -o tsv)
export ENV_ID=$(az containerapp env show -g "$RG" -n "$ENV_NAME" --query id -o tsv)
export ACR_SERVER="${ACR}.azurecr.io"
export ACR_USER=$(az acr credential show -n "$ACR" --query username -o tsv)
export ACR_PASSWORD=$(az acr credential show -n "$ACR" --query "passwords[0].value" -o tsv)
export IMAGE="${ACR_SERVER}/csclbot:${TAG}"
export HASH_SALT=$(python3 -c "import secrets; print(secrets.token_hex(16))")
export SITE_KEY TURNSTILE_SECRET ANTHROPIC_API_KEY

envsubst < deploy/containerapp-staging.yaml > "$RENDERED"
if az containerapp show -g "$RG" -n csclbot-staging >/dev/null 2>&1; then
  az containerapp update -g "$RG" -n csclbot-staging --yaml "$RENDERED" >/dev/null
else
  az containerapp create -g "$RG" -n csclbot-staging --yaml "$RENDERED" >/dev/null
fi
FQDN=$(az containerapp show -g "$RG" -n csclbot-staging --query properties.configuration.ingress.fqdn -o tsv)
echo "Staging is at https://$FQDN (the first visit after idle takes about a minute)"
echo "Add $FQDN to the hostnames of your Cloudflare Turnstile widget if it is not covered yet."
echo "Staging logs: the 'state' share, folder staging/logs"
