#!/usr/bin/env bash
# Enable HTTPS and a dedicated mDNS hostname on an existing Ubuntu installation.
set -euo pipefail

name=${1:-}
if (( EUID != 0 )) || [[ ! $name =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.local$ ]]; then
    echo "Usage: sudo bash configure_https.sh messenger-name.local" >&2
    exit 2
fi

service=lan-messenger.service
checkout=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
if [[ $(systemctl show "$service" -p User --value) != lan-messenger ||
      $(systemctl show "$service" -p WorkingDirectory --value) != "$checkout" ]]; then
    echo "Run this script from the checkout used by the installed LAN Messenger service." >&2
    exit 1
fi
for command in openssl curl flock; do
    command -v "$command" >/dev/null
done
/usr/bin/python3 -B -c 'import dbus'
systemctl is-active --quiet avahi-daemon.service

umask 077
base=/etc/lan-messenger
ca_dir=$base/ca
overrides=/etc/systemd/system/$service.d
override=$overrides/https.conf
marker='# Managed by LAN Messenger configure_https.sh'
if [[ -f $override ]] && [[ $(head -n 1 "$override") != "$marker" ]]; then
    echo "An HTTPS override already exists at $override." >&2
    exit 1
fi
install -d -m 0755 "$base" "$overrides"
exec 9>"$base/setup.lock"
flock -x 9
work=$(mktemp -d "$base/.setup.XXXXXXXX")
materials=
override_written=0
complete=0

cleanup() {
    if (( ! complete )); then
        if (( override_written )); then
            echo "HTTPS activation failed. Restoring the previous service configuration." >&2
            if [[ -f $work/previous.conf ]]; then
                install -m 0644 "$work/previous.conf" "$override"
            else
                rm -f -- "$override"
            fi
            systemctl daemon-reload && systemctl restart "$service" || true
        fi
        if [[ -n $materials ]]; then
            rm -f -- "$materials/server.key" "$materials/server.crt"
            rmdir -- "$materials"
        fi
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT

if [[ ! -d $ca_dir ]]; then
    install -d -m 0700 "$work/ca"
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -noenc \
        -keyout "$work/ca/key.pem" -out "$work/ca/ca.crt" -days 1825 -sha256 \
        -subj '/CN=LAN Messenger Local CA' -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
        -addext 'keyUsage=critical,keyCertSign,cRLSign'
    mv -T -- "$work/ca" "$ca_dir"
fi
install -m 0644 "$ca_dir/ca.crt" "$base/lan-messenger-ca.crt"
openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -noenc \
    -keyout "$work/server.key" -out "$work/server.csr" -subj "/CN=$name"
cat > "$work/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature
extendedKeyUsage=serverAuth
subjectAltName=DNS:$name
EOF
openssl x509 -req -in "$work/server.csr" -CA "$ca_dir/ca.crt" -CAkey "$ca_dir/key.pem" \
    -set_serial "0x$(openssl rand -hex 16)" -days 365 -sha256 -extfile "$work/server.ext" -out "$work/server.crt"
openssl verify -purpose sslserver -verify_hostname "$name" -CAfile "$base/lan-messenger-ca.crt" "$work/server.crt"

materials=$(mktemp -d "$base/server.XXXXXXXX")
chgrp lan-messenger "$materials"
chmod 0750 "$materials"
install -g lan-messenger -m 0640 "$work/server.key" "$materials/server.key"
install -g lan-messenger -m 0640 "$work/server.crt" "$materials/server.crt"
cat > "$work/https.conf" <<EOF
$marker
[Unit]
Wants=avahi-daemon.service
After=avahi-daemon.service

[Service]
Environment=LAN_MESSENGER_HOSTNAME=$name
Environment=LAN_MESSENGER_TLS_CERT=$materials/server.crt
Environment=LAN_MESSENGER_TLS_KEY=$materials/server.key
Environment=LAN_MESSENGER_PUBLISH_MDNS=1
EOF
if [[ -f $override ]]; then
    cp -- "$override" "$work/previous.conf"
fi
install -m 0644 "$work/https.conf" "$override"
override_written=1
systemctl daemon-reload
systemctl restart "$service"

url="https://$name:8765"
for (( attempt = 0; attempt < 15; attempt++ )); do
    if curl --noproxy '*' -fsS --max-time 2 --cacert "$base/lan-messenger-ca.crt" \
        "$url/health" -o "$work/health.json" 2>/dev/null &&
       /usr/bin/python3 -B -c 'import json, sys; assert json.load(open(sys.argv[1]))["app"] == "lan-messenger"' "$work/health.json"; then
        complete=1
        printf 'LAN Messenger is ready at %s/\n' "$url"
        printf 'Public CA certificate for client devices: %s\n' "$base/lan-messenger-ca.crt"
        exit 0
    fi
    sleep 1
done
echo "The HTTPS health check did not pass. See: journalctl -u $service -n 30" >&2
exit 1
