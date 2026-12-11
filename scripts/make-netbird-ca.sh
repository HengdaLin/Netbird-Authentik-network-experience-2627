#!/usr/bin/env bash
# make-netbird-ca.sh: private CA + server certificate for a non-public NetBird FQDN.
#   make-netbird-ca.sh <outdir> <fqdn>
# Produces: ca.crt, ca.key (600), <fqdn>.crt, <fqdn>.key (600)
# Matches the lab: "NetBird Lab CA" (10 years), server cert ~825 days with SAN + serverAuth.
# An existing CA in <outdir> is reused, so re-running it only renews the server cert.
set -euo pipefail
OUT=${1:?outdir}; FQDN=${2:?fqdn}
mkdir -p "$OUT"; cd "$OUT"; umask 077

if [[ ! -f ca.key ]]; then
  openssl req -x509 -new -newkey rsa:4096 -nodes -sha256 -days 3650 \
    -keyout ca.key -out ca.crt -subj "/O=NetBird Lab/CN=NetBird Lab CA" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign"
  chmod 644 ca.crt
fi

openssl req -new -newkey rsa:2048 -nodes -keyout "$FQDN.key" -out "$FQDN.csr" -subj "/CN=$FQDN"
openssl x509 -req -in "$FQDN.csr" -CA ca.crt -CAkey ca.key -CAcreateserial -sha256 -days 825 \
  -out "$FQDN.crt" -extfile <(printf '%s\n' \
    "subjectAltName=DNS:$FQDN" "keyUsage=digitalSignature,keyEncipherment" "extendedKeyUsage=serverAuth")
rm -f "$FQDN.csr"; chmod 644 "$FQDN.crt"
openssl verify -CAfile ca.crt "$FQDN.crt"
echo "Give clients: $OUT/ca.crt   Keep private: $OUT/ca.key"
