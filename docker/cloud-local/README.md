# Self-hosted cloud for the SIL (local replacement for AWS IoT Core + Timestream)

The AWS IoT Core trial behind `gateway/cloud_connector` ended. This stack plays the cloud side on one Linux host (the
bench laptop) with common open tools, and keeps the connector code and its TLS + X.509 contract unchanged.

```
SIL host (sil.taktflow-systems.com)                 cloud host (bench laptop)
  can_gateway / ml_inference                          sil-tunnel        ssh -L 127.0.0.1:11883 -> SIL 127.0.0.1:1883
        |                                              cloud-connector  gateway/cloud_connector (edge -> cloud)
  Mosquitto 127.0.0.1:1883  <====== SSH (22) =======        |  mTLS 8883, client cert CN taktflow-sil-001
                                                       cloud-broker     Mosquitto, require_certificate (AWS IoT stand-in)
                                                            |  mTLS, CN telegraf
                                                       telegraf         MQTT -> InfluxDB (IoT Rule stand-in)
                                                       influxdb         bucket vehicle, 30 d (Timestream stand-in)
                                                       grafana :3000    dashboard "Taktflow SIL — Cloud Telemetry"
```

| Service | Image | Port on the host |
|---|---|---|
| sil-tunnel | `Dockerfile.sil-tunnel` (alpine + openssh-client) | 127.0.0.1:11883 (host network) |
| cloud-connector | `gateway/cloud_connector/Dockerfile` | none (host network) |
| cloud-broker | `eclipse-mosquitto:2.0.20` | 8883 (mutual TLS only) |
| telegraf | `telegraf:1.32` | none |
| influxdb | `influxdb:2.7` | 127.0.0.1:8086 |
| grafana | `grafana/grafana:11.4.0` | 3000 (anonymous viewers; admin for edits) |

## Data

The connector forwards `CLOUD_FORWARD_TOPICS` (compose default): `vehicle/telemetry`, `vehicle/dtc/new`,
`vehicle/alerts`, `taktflow/cloud/status`, `taktflow/telemetry/stats/can_msgs_per_sec` and the decoded CAN signals of
the main messages (`taktflow/can/<message>/<signal>`: vehicle state, battery, motor, steering, brake, pedal, lidar,
safety controller, zone ECU heartbeats, DTC broadcast). Without the variable the connector keeps its AWS budget list.
`DEVICE_ID` is the client certificate CN and must stay equal to the device user in `mosquitto.acl`;
`gateway/cloud_connector/tests/test_cloud_local_config.py` checks this and that every ingested topic is forwarded.

InfluxDB measurements (bucket `vehicle`, org `taktflow`):

| Measurement | Source topic | Tags | Fields |
|---|---|---|---|
| `can` | `taktflow/can/+/+` | `message`, `signal` | `value` (last value per second; E2E, CRC and raw frames dropped) |
| `can_stats` | `taktflow/telemetry/stats/can_msgs_per_sec` | | `value` |
| `vehicle_telemetry` | `vehicle/telemetry` | | `motor_speed_rpm`, `battery_voltage_v`, `vehicle_state` |
| `anomaly` | `vehicle/alerts` | `anomaly_type` | `anomaly_score`, `features_*` |
| `dtc` | `vehicle/dtc/new` | `dtc`, `type` | `status`, `ecu_source`, `occurrence`, `freeze_frame_*` |
| `cloud_connector` | `taktflow/cloud/status` | | `connected`, `msgs_sent`, `msgs_buffered`, `uptime_s` |

## Set up (once per cloud host)

1. Host key of the SIL host in `~/.ssh/known_hosts` (connect once with ssh and check the fingerprint).
2. `scripts/cloud-local-setup.sh init` creates in `~/.config/taktflow-cloud` (mode 700, outside the repo): a local CA,
   broker, device and Telegraf certificates, the tunnel key, `known_hosts` for the tunnel and `.env` with generated
   InfluxDB and Grafana secrets. Idempotent: a rerun prints `same` for what exists.
3. SIL broker password: pipe `MQTT_PASSWORD` of the SIL host `docker/.env` into
   `scripts/cloud-local-setup.sh init --sil-mqtt-password-stdin` (it never appears on a command line).
4. Authorise the tunnel key on the SIL host with taktflow-infra
   `TAKTFLOW_TUNNEL_PUBKEY=<tunnel key .pub> scripts/bootstrap-host.sh sil-a --accounts-only`: the key may only forward
   to 127.0.0.1:1883 (no shell, no other port).
5. `scripts/cloud-local-setup.sh up` builds and starts the stack; every service restarts with Docker after a reboot.

## Operate

- `scripts/cloud-local-setup.sh status`: container state, the last connector log lines, points per measurement in the
  last minute.
- Grafana: `http://<cloud host>:3000/` opens the dashboard; sign in as `admin` with `GRAFANA_ADMIN_PASSWORD` from the
  state `.env` to edit. Provisioned dashboards are read-only; change `grafana/dashboards/taktflow-cloud.json` instead.
- Connector health is published back to the SIL broker as `taktflow/cloud/status` every 30 s and shown as
  "SIL → cloud link".
- Certificates are valid for 825 days (CA 10 years); delete a leaf certificate and rerun `init` to reissue it.

## Troubleshooting

| Symptom | Check |
|---|---|
| `sil-tunnel` restarting | `docker compose -p taktflow-cloud logs sil-tunnel`: `Permission denied` = key not authorised (step 4); `Host key verification failed` = SIL host key changed, verify and refresh `tunnel/known_hosts` |
| Connector logs `Local MQTT connect failed: rc=Not authorized` | `SIL_MQTT_PASSWORD` in the state `.env` differs from the SIL host after a rotation; rerun step 3, then `up` |
| Connector logs `AWS IoT connect failed` | broker certificates: `openssl verify -CAfile certs/ca/root-CA.pem certs/device/device.crt`; broker log shows the TLS error |
| Panels empty, link UP | `docker compose -p taktflow-cloud logs telegraf` for parse or write errors; InfluxDB token in `.env` must match the one InfluxDB was created with (first start only) |
