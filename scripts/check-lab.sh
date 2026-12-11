#!/usr/bin/env bash
# check-lab.sh: read-only health check for the Authentik + NetBird lab.
# Run on either server or on a client that has the hosts entries and trusts both CAs.
# Override with env vars: AK=authentik.test.lab NB=netbird.test.lab SLUG=netbird
#   CA_FILE=/path/bundle.crt  (if the CAs are not in the system trust store)
# Needs: curl, jq
set -uo pipefail
if [ -n "${CA_FILE:-}" ]; then curl() { command curl --cacert "$CA_FILE" "$@"; }; export -f curl; export CA_FILE; fi
AK=${AK:-authentik.test.lab}; NB=${NB:-netbird.test.lab}; SLUG=${SLUG:-netbird}
PASS=0; FAIL=0
ok()  { echo "PASS  $1"; PASS=$((PASS+1)); }
bad() { echo "FAIL  $1"; FAIL=$((FAIL+1)); }
chk() { if eval "$2" >/dev/null 2>&1; then ok "$1"; else bad "$1"; fi; }

echo "== names"
chk "$AK resolves" "getent hosts $AK"
chk "$NB resolves" "getent hosts $NB"

echo "== TLS (${CA_FILE:-system trust store}, no -k)"
chk "https://$AK trusted" "curl -sS -o /dev/null https://$AK/"
chk "https://$NB trusted" "curl -sS -o /dev/null https://$NB/"

echo "== Authentik OIDC"
D=$(curl -sS "https://$AK/application/o/$SLUG/.well-known/openid-configuration" 2>/dev/null)
chk "discovery returns JSON" "jq -e .issuer <<<'$D'"
chk "issuer = https://$AK/application/o/$SLUG/" "[ \"\$(jq -r .issuer <<<'$D')\" = https://$AK/application/o/$SLUG/ ]"
for s in openid email profile groups; do
  chk "scope '$s' offered" "jq -e '.scopes_supported|index(\"$s\")' <<<'$D'"
done
chk "JWKS reachable" "curl -sS -f \"\$(jq -r .jwks_uri <<<'$D')\""

echo "== NetBird"
chk "embedded IdP discovery" "curl -sS -f https://$NB/oauth2/.well-known/openid-configuration"
chk "dashboard 200" "[ \"\$(curl -sS -o /dev/null -w '%{http_code}' https://$NB/)\" = 200 ]"

if command -v docker >/dev/null && docker ps >/dev/null 2>&1; then
  echo "== containers on this host"
  for c in $(docker ps --format '{{.Names}}'); do
    st=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$c")
    case "$st" in healthy|running) ok "$c $st" ;; *) bad "$c $st" ;; esac
  done
  if docker ps --format '{{.Names}}' | grep -qx netbird-server; then
    chk "netbird-server resolves $AK" "docker exec netbird-server getent hosts $AK"
  fi
  if ss -tln | grep -q ':9000 '; then
    chk "authentik :9000 loopback-only" "! ss -tln | grep -E '(0\.0\.0\.0|\[::\]):9000 '"
  fi
fi

echo "== $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
