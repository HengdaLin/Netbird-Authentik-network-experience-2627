#!/usr/bin/env bash
# offboard-user.sh: cut a user's access in Authentik AND NetBird.
#
#   offboard-user.sh -c <envfile> <authentik-username> [--apply] [--delete-peers]
#
# Default is a DRY RUN: it only reads and prints what it would change.
#   --apply          deactivate in Authentik, delete sessions/OAuth tokens, block in NetBird
#   --delete-peers   (with --apply) also delete the user's NetBird peers
#
# Needs: bash, curl, jq. See docs/10-offboarding.md.
set -euo pipefail

usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit "${1:-1}"; }

CONF="" USERNAME="" APPLY=0 DELETE_PEERS=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    -c) CONF="$2"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    --delete-peers) DELETE_PEERS=1; shift ;;
    -h|--help) usage 0 ;;
    -*) echo "unknown option $1" >&2; usage ;;
    *) USERNAME="$1"; shift ;;
  esac
done
[[ -n "$CONF" && -n "$USERNAME" ]] || usage
[[ -r "$CONF" ]] || { echo "cannot read $CONF" >&2; exit 1; }
# shellcheck disable=SC1090
source "$CONF"
: "${AUTHENTIK_URL:?}" "${AUTHENTIK_TOKEN_FILE:?}" "${NETBIRD_URL:?}" "${NETBIRD_PAT_FILE:?}"
for f in "$AUTHENTIK_TOKEN_FILE" "$NETBIRD_PAT_FILE"; do
  [[ -s "$f" ]] || { echo "token file $f is missing or empty" >&2; exit 1; }
done

CURL=(curl -sS --fail-with-body)
[[ -n "${CA_FILE:-}" ]] && CURL+=(--cacert "$CA_FILE")

ak()  { "${CURL[@]}" -H "Authorization: Bearer $(cat "$AUTHENTIK_TOKEN_FILE")" \
          -H 'Content-Type: application/json' -X "$1" "$AUTHENTIK_URL/api/v3$2" ${3:+-d "$3"}; }
nb()  { "${CURL[@]}" -H "Authorization: Token $(cat "$NETBIRD_PAT_FILE")" \
          -H 'Content-Type: application/json' -X "$1" "$NETBIRD_URL/api$2" ${3:+-d "$3"}; }
do_() { if (( APPLY )); then echo "  -> $*"; "$@" >/dev/null; else echo "  [dry-run] $*"; fi; }

mode=$([[ $APPLY -eq 1 ]] && echo APPLY || echo DRY-RUN)
echo "== Offboarding '$USERNAME' ($mode)"

# ---------------------------------------------------------------- Authentik
echo "== Authentik ($AUTHENTIK_URL)"
AKU=$(ak GET "/core/users/?username=$(jq -rn --arg u "$USERNAME" '$u|@uri')") \
  || { echo "  Authentik API call failed (check AUTHENTIK_TOKEN_FILE, CA_FILE, URL)" >&2; exit 6; }
U=$(jq '.results[0] // empty' <<<"$AKU")
[[ -n "$U" ]] || { echo "  user '$USERNAME' not found in Authentik" >&2; exit 2; }
PK=$(jq -r .pk <<<"$U"); EMAIL=$(jq -r '.email // ""' <<<"$U")
echo "  pk=$PK email=${EMAIL:-<none>} active=$(jq -r .is_active <<<"$U")" \
     "groups=$(jq -c '[.groups_obj[]?.name]' <<<"$U")"

if [[ "$(jq -r .is_active <<<"$U")" == "true" ]]; then
  do_ ak PATCH "/core/users/$PK/" '{"is_active": false}'
else
  echo "  already inactive"
fi

SESS=$(ak GET "/core/authenticated_sessions/?user__username=$(jq -rn --arg u "$USERNAME" '$u|@uri')" \
       | jq -r '.results[].uuid' || true)
echo "  sessions: $(wc -w <<<"$SESS")"
for s in $SESS; do do_ ak DELETE "/core/authenticated_sessions/$s/"; done

for kind in refresh_tokens access_tokens; do
  IDS=$(ak GET "/oauth2/$kind/?user=$PK" 2>/dev/null | jq -r '.results[].id' || true)
  echo "  oauth2 $kind: $(wc -w <<<"$IDS")"
  for t in $IDS; do do_ ak DELETE "/oauth2/$kind/$t/"; done
done

# ---------------------------------------------------------------- NetBird
echo "== NetBird ($NETBIRD_URL)"
if [[ -z "$EMAIL" ]]; then
  echo "  Authentik user has no email: find and block them by hand in the NetBird dashboard" >&2
  exit 3
fi
ALLU=$(nb GET /users) || { echo "  NetBird API call failed (check NETBIRD_PAT_FILE, CA_FILE, URL)" >&2; exit 6; }
NU=$(jq --arg e "$EMAIL" '[.[] | select((.email // "" | ascii_downcase) == ($e|ascii_downcase))]' <<<"$ALLU")
case "$(jq length <<<"$NU")" in
  0) echo "  no NetBird user with email $EMAIL (never logged in?), nothing to block"; exit 0 ;;
  1) ;;
  *) echo "  several NetBird users with email $EMAIL, resolve by hand:" >&2; jq -c '.[]|{id,name,role}' <<<"$NU" >&2; exit 4 ;;
esac
NU=$(jq '.[0]' <<<"$NU"); NID=$(jq -r .id <<<"$NU"); ROLE=$(jq -r .role <<<"$NU")
echo "  id=$NID role=$ROLE blocked=$(jq -r .is_blocked <<<"$NU") auto_groups=$(jq -c .auto_groups <<<"$NU")"
if [[ "$ROLE" == "owner" ]]; then
  echo "  refusing to block the account OWNER: transfer ownership first" >&2; exit 5
fi

if [[ "$(jq -r .is_blocked <<<"$NU")" != "true" ]]; then
  BODY=$(jq -c '{role, auto_groups, is_blocked: true}' <<<"$NU")
  do_ nb PUT "/users/$NID" "$BODY"
else
  echo "  already blocked"
fi

ALLP=$(nb GET /peers) || { echo "  NetBird API call failed listing peers" >&2; exit 6; }
PEERS=$(jq -r --arg id "$NID" '.[] | select(.user_id == $id) | "\(.id) \(.name) \(.ip)"' <<<"$ALLP")
echo "  peers: $(grep -c . <<<"$PEERS" || true)"
while read -r pid pname pip; do
  [[ -n "${pid:-}" ]] || continue
  if (( DELETE_PEERS )); then do_ nb DELETE "/peers/$pid"; else echo "  keep peer $pname ($pip): use --delete-peers to remove"; fi
done <<<"$PEERS"

echo "== done ($mode)"
