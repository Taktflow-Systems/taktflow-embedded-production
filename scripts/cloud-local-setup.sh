#!/usr/bin/env bash
# Self-hosted cloud for the SIL (replaces scripts/aws-iot-setup.sh). Usage: init | up | status. See docker/cloud-local/README.md.
# State (certs, tunnel key, secrets) lives outside the repo in CLOUD_STATE_DIR, default ~/.config/taktflow-cloud, mode 700.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
COMPOSE_FILE="$REPO_ROOT/docker/docker-compose.cloud-local.yml"
STATE="${CLOUD_STATE_DIR:-$HOME/.config/taktflow-cloud}"
ENV_FILE="$STATE/.env"
SIL_HOST="${SIL_HOST:-sil.taktflow-systems.com}"
DEVICE_ID="${DEVICE_ID:-taktflow-sil-001}"
CERT_DAYS="${CERT_DAYS:-825}"

die() { echo "cloud-local-setup: $*" >&2; exit 1; }
say() { printf '%-8s %s\n' "$1" "$2"; }

usage() {
  cat <<EOF
usage: $0 init [--sil-mqtt-password-stdin]   create certs, tunnel key, known_hosts and secrets (idempotent)
       $0 up                                 build and start the stack (docker compose up -d --build)
       $0 status                             container state, tunnel and latest points in InfluxDB
EOF
  exit 2
}

env_get() { [ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1 || true; }

env_set() {
  local key="$1" val="$2" tmp
  tmp="$(mktemp "$STATE/.env.XXXXXX")"
  { [ -f "$ENV_FILE" ] && grep -v "^$key=" "$ENV_FILE" || true; printf '%s=%s\n' "$key" "$val"; } > "$tmp"
  chmod 600 "$tmp"; mv "$tmp" "$ENV_FILE"
}

env_default() {
  if [ -n "$(env_get "$1")" ]; then say same "$1"; else env_set "$1" "$2"; say created "$1"; fi
}

# Leaf certificate signed by the local CA: issue <dir> <name> <CN> [SAN].
issue() {
  local dir="$1" name="$2" cn="$3" san="${4:-}" ca="$STATE/certs/ca"
  if [ -s "$dir/$name.crt" ] && openssl verify -CAfile "$ca/root-CA.pem" "$dir/$name.crt" >/dev/null 2>&1; then
    say same "certificate $cn"; return
  fi
  openssl ecparam -name prime256v1 -genkey -noout -out "$dir/$name.key"
  openssl req -new -key "$dir/$name.key" -subj "/O=Taktflow/CN=$cn" -out "$dir/$name.csr"
  {
    echo "basicConstraints=critical,CA:FALSE"
    echo "keyUsage=critical,digitalSignature,keyEncipherment"
    if [ -n "$san" ]; then echo "extendedKeyUsage=serverAuth"; echo "subjectAltName=$san"; else echo "extendedKeyUsage=clientAuth"; fi
  } > "$dir/$name.ext"
  openssl x509 -req -in "$dir/$name.csr" -CA "$ca/root-CA.pem" -CAkey "$ca/ca.key" -CAcreateserial \
    -days "$CERT_DAYS" -sha256 -extfile "$dir/$name.ext" -out "$dir/$name.crt" 2>/dev/null
  rm -f "$dir/$name.csr" "$dir/$name.ext"
  chmod 600 "$dir/$name.key" "$dir/$name.crt"
  cp "$ca/root-CA.pem" "$dir/root-CA.pem"; chmod 600 "$dir/root-CA.pem"
  say created "certificate $cn"
}

cmd_init() {
  local pw_stdin=0
  while [ $# -gt 0 ]; do
    case "$1" in --sil-mqtt-password-stdin) pw_stdin=1; shift ;; *) usage ;; esac
  done
  command -v openssl >/dev/null || die "openssl is required"
  command -v ssh-keygen >/dev/null || die "ssh-keygen is required"
  umask 077
  install -d -m 700 "$STATE" "$STATE/certs" "$STATE/certs/ca" "$STATE/certs/broker" \
    "$STATE/certs/device" "$STATE/certs/telegraf" "$STATE/certs/xil" "$STATE/tunnel"

  local ca="$STATE/certs/ca"
  if [ -s "$ca/root-CA.pem" ] && [ -s "$ca/ca.key" ]; then say same "local CA"; else
    openssl ecparam -name prime256v1 -genkey -noout -out "$ca/ca.key"
    openssl req -x509 -new -key "$ca/ca.key" -sha256 -days 3650 -subj "/O=Taktflow/CN=Taktflow local cloud CA" \
      -addext "basicConstraints=critical,CA:TRUE" -addext "keyUsage=critical,keyCertSign,cRLSign" -out "$ca/root-CA.pem"
    chmod 600 "$ca/ca.key" "$ca/root-CA.pem"; say created "local CA"
  fi

  issue "$STATE/certs/broker" server cloud-broker \
    "DNS:localhost,DNS:cloud-broker,DNS:$(hostname),DNS:$(hostname).local,IP:127.0.0.1"
  issue "$STATE/certs/device" device "$DEVICE_ID"
  # cloud_connector expects the AWS IoT file names.
  cp "$STATE/certs/device/device.crt" "$STATE/certs/device/device.cert.pem"
  cp "$STATE/certs/device/device.key" "$STATE/certs/device/device.private.key"
  chmod 600 "$STATE/certs/device/"*
  issue "$STATE/certs/telegraf" telegraf telegraf
  issue "$STATE/certs/xil" xil taktflow-xil

  local key="$STATE/tunnel/id_ed25519"
  if [ -s "$key" ]; then say same "tunnel key"; else
    ssh-keygen -q -t ed25519 -N "" -C "taktflow-cloud-tunnel" -f "$key"; say created "tunnel key"
  fi
  if [ -s "$STATE/tunnel/known_hosts" ]; then say same "known_hosts $SIL_HOST"; else
    ssh-keygen -F "$SIL_HOST" -f "$HOME/.ssh/known_hosts" | grep -v '^#' > "$STATE/tunnel/known_hosts" \
      || die "no host key for $SIL_HOST in ~/.ssh/known_hosts; connect once with ssh and verify the fingerprint"
    say created "known_hosts $SIL_HOST (from ~/.ssh/known_hosts)"
  fi
  chmod 600 "$STATE/tunnel/"*

  env_default CLOUD_STATE_DIR "$STATE"
  env_default CLOUD_UID "$(id -u)"
  env_default CLOUD_GID "$(id -g)"
  env_default SIL_HOST "$SIL_HOST"
  env_default DEVICE_ID "$DEVICE_ID"
  env_default INFLUX_TOKEN "$(openssl rand -hex 32)"
  env_default INFLUX_ADMIN_PASSWORD "$(openssl rand -hex 16)"
  env_default GRAFANA_ADMIN_PASSWORD "$(openssl rand -hex 16)"
  if [ "$pw_stdin" = 1 ]; then
    local pw; IFS= read -r pw || true
    [ -n "$pw" ] || die "empty SIL MQTT password on stdin"
    env_set SIL_MQTT_PASSWORD "$pw"; say set "SIL_MQTT_PASSWORD"
  elif [ -z "$(env_get SIL_MQTT_PASSWORD)" ]; then
    say missing "SIL_MQTT_PASSWORD: rerun init with --sil-mqtt-password-stdin (value of MQTT_PASSWORD in the SIL host docker/.env)"
  else say same "SIL_MQTT_PASSWORD"; fi

  echo
  echo "Authorise the tunnel key on the SIL host (forwarding to 127.0.0.1:1883 only), from taktflow-infra:"
  echo "  TAKTFLOW_TUNNEL_PUBKEY=<copy of $key.pub> ... scripts/bootstrap-host.sh sil-a --accounts-only"
  echo "Public key: $(cut -d' ' -f1,2 "$key.pub")"
}

compose() { docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" "$@"; }

cmd_up() {
  [ -f "$ENV_FILE" ] || die "no $ENV_FILE; run init first"
  [ -n "$(env_get SIL_MQTT_PASSWORD)" ] || die "SIL_MQTT_PASSWORD missing; run init --sil-mqtt-password-stdin"
  compose up -d --build --remove-orphans
  local tok; tok="$(env_get INFLUX_TOKEN)"
  if compose exec -T influxdb influx bucket list --org taktflow --token "$tok" --name pipeline >/dev/null 2>&1; then
    say same "bucket pipeline"
  else
    compose exec -T influxdb influx bucket create --org taktflow --token "$tok" --name pipeline --retention 7d >/dev/null
    say created "bucket pipeline (Telegraf self-metrics, 7 d)"
  fi
  # Bind-mounted configs do not trigger a recreate; restart their readers so edits take effect.
  compose restart cloud-broker telegraf gateway
  compose ps
}

cmd_status() {
  [ -f "$ENV_FILE" ] || die "no $ENV_FILE; run init first"
  compose ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
  echo
  compose logs --tail 5 cloud-connector 2>&1 | tail -n 5
  echo
  local flux='from(bucket:"vehicle") |> range(start:-1m) |> group(columns:["_measurement"]) |> count() |> keep(columns:["_measurement","_value"])'
  compose exec -T influxdb influx query --org taktflow --token "$(env_get INFLUX_TOKEN)" --raw "$flux" 2>&1 \
    | awk -F, '/^,_result/ || /^,,/ {print}' | head -n 20 || true
}

case "${1:-}" in
  init) shift; cmd_init "$@" ;;
  up) cmd_up ;;
  status) cmd_status ;;
  *) usage ;;
esac
