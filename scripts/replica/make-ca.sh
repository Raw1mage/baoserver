#!/usr/bin/env bash
# make-ca.sh — cloud/server-replica R1 step-2 prep (DD-14/DD-15): dedicated replica CA (NOT the mitm CA)
# and one TLS leaf whose SAN covers every replicated name, plus the Android 5.1 system-store file
# <subject_hash_old>.0 (PEM + `openssl x509 -text -fingerprint` text, the AOSP cacerts layout).
# Keys stay in work/recon/secret/replica-ca/ (0700 dir, 0600 files). The CA key is created once and reused.
# Outputs (public): work/device/r1-step2/{ca.pem,<hash>.0,leaf.pem,SHA256SUMS-ca.txt}
set -euo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
SEC="$REPO/work/recon/secret/replica-ca"; PUB="$REPO/work/device/r1-step2"
FRONT_IP="${FRONT_IP:-192.168.50.10}"
NAMES=(jp-ovs.ainirobot.com jp-passport.ainirobot.com jp-xiaobaoapispeaker.ainirobot.com jp-h2asr.ainirobot.com
       jp-h2tts.ainirobot.com jp-api.update.ainirobot.com xb.asr.ainirobot.com)
umask 077
mkdir -p -m 700 "$SEC"; mkdir -p "$PUB"
if [ ! -s "$SEC/ca.key" ]; then
  openssl genrsa -out "$SEC/ca.key" 2048 2>/dev/null
  openssl req -x509 -new -sha256 -key "$SEC/ca.key" -days 3650 -out "$SEC/ca.pem" \
    -subj "/O=baobao replica/CN=baobao replica root CA 2026" \
    -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash"
fi
san=""; for n in "${NAMES[@]}"; do san+="DNS:$n,"; done; san+="IP:$FRONT_IP"
openssl genrsa -out "$SEC/leaf.key" 2048 2>/dev/null
openssl req -new -sha256 -key "$SEC/leaf.key" -subj "/O=baobao replica/CN=jp-ovs.ainirobot.com" -out "$SEC/leaf.csr"
printf 'basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=%s\nauthorityKeyIdentifier=keyid\nsubjectKeyIdentifier=hash\n' "$san" >"$SEC/leaf.ext"
openssl x509 -req -sha256 -in "$SEC/leaf.csr" -CA "$SEC/ca.pem" -CAkey "$SEC/ca.key" -CAcreateserial \
  -days 825 -extfile "$SEC/leaf.ext" -out "$SEC/leaf.pem" 2>/dev/null
cat "$SEC/leaf.pem" "$SEC/ca.pem" >"$SEC/leaf-chain.pem"
chmod 600 "$SEC"/*
openssl verify -CAfile "$SEC/ca.pem" "$SEC/leaf.pem"
umask 022
H=$(openssl x509 -in "$SEC/ca.pem" -noout -subject_hash_old)
cp "$SEC/ca.pem" "$PUB/ca.pem"; cp "$SEC/leaf.pem" "$PUB/leaf.pem"
{ cat "$SEC/ca.pem"; openssl x509 -in "$SEC/ca.pem" -noout -text -fingerprint -sha1; } >"$PUB/$H.0"
( cd "$PUB" && sha256sum ca.pem leaf.pem "$H.0" >SHA256SUMS-ca.txt )
echo "subject_hash_old=$H"; cat "$PUB/SHA256SUMS-ca.txt"
