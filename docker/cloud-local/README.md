# Self-hosted cloud for the SIL (local replacement for AWS IoT Core + Timestream)

The AWS IoT Core trial behind `gateway/cloud_connector` ended. This stack plays the cloud side on one Linux host (the
bench laptop) with common open tools, keeps the connector code and its TLS + X.509 contract, receives every SIL CAN
signal, and lets Grafana drive the SIL (fault scenarios, reset, E2E test suite) and report the results.

```
SIL host (sil.taktflow-systems.com)                 cloud host (bench laptop)
  can_gateway / ml_inference / fault_inject           sil-tunnel        ssh -L 127.0.0.1:11883 -> SIL 127.0.0.1:1883
        |                                              cloud-connector  gateway/cloud_connector (edge -> cloud)
  Mosquitto 127.0.0.1:1883  <====== SSH (22) =======        |  mTLS 8883, client cert CN taktflow-sil-001
                                                       cloud-broker     Mosquitto, require_certificate (AWS IoT stand-in)
                                                            |  mTLS, CN telegraf
                                                       telegraf         MQTT -> InfluxDB (IoT Rule stand-in)
                                                       influxdb         bucket vehicle 30 d, bucket pipeline 7 d
                                                       grafana          9 dashboards, 7 alert rules, control forms
  /api/fault/*, /api/test/*  <====== HTTPS (443) ===== gateway :3000    nginx: Grafana + /sil-api/ (control, same origin)
```

| Service | Image | Port on the host |
|---|---|---|
| sil-tunnel | `Dockerfile.sil-tunnel` (alpine + openssh-client) | 127.0.0.1:11883 (host network) |
| cloud-connector | `gateway/cloud_connector/Dockerfile` | none (host network) |
| cloud-broker | `eclipse-mosquitto:2.0.20` | 8883 (mutual TLS only) |
| telegraf | `telegraf:1.32` | none |
| influxdb | `influxdb:2.7` | 127.0.0.1:8086 |
| grafana | `grafana/grafana:11.4.0` + plugin `volkovlabs-form-panel` (Business Forms) | 127.0.0.1:3001 (direct, for debugging) |
| gateway | `nginx:1.27-alpine` | 3000: the address to open |

## Data

The connector forwards `CLOUD_FORWARD_TOPICS` (compose default): `vehicle/#`, `taktflow/can/#` (every decoded SIL
CAN signal and the raw payload of every message), `taktflow/telemetry/#`, `taktflow/anomaly/#`, `taktflow/alerts/#`,
`taktflow/test/#`, `taktflow/control/#`, `taktflow/sap/#` and `taktflow/cloud/status`. It never forwards the command
direction (`taktflow/command/#`). Without the variable the connector keeps its AWS budget list.
`DEVICE_ID` is the client certificate CN and must stay equal to the device user in `mosquitto.acl`.

InfluxDB bucket `vehicle` (org `taktflow`, 30 days):

| Measurement | Source topic | Tags | Fields |
|---|---|---|---|
| `can` | `taktflow/can/<message>/<signal>` | `message`, `signal` | `value`: every decoded signal incl. E2E counters, last value per second; `DTC_Broadcast` keeps every 5 Hz sample so a frame's signals stay together |
| `can_frame` | `taktflow/can/<message>/_raw` | `message` | `value`: raw payload (hex), last per second |
| `can_stats` | `taktflow/telemetry/stats/can_msgs_per_sec` | | `value` |
| `vehicle_telemetry` | `vehicle/telemetry` | | `motor_speed_rpm`, `battery_voltage_v`, `vehicle_state` |
| `anomaly` | `vehicle/alerts` | `anomaly_type` | `anomaly_score`, `features_*` |
| `anomaly_score` | `taktflow/anomaly/score` | | `score`, `raw`, `features_*` |
| `dtc` | `taktflow/alerts/dtc/<code>` | `dtc`, `type` | `status`, `ecu_source`, `occurrence`, ... |
| `sap_notification` | `taktflow/sap/notification` | `dtc_code`, `defect_code`, `priority`, `plant` | `notification_id`, `defect_text`, `status`, `event` |
| `control_lock` | `taktflow/control/lock` | | `locked`, `remaining_sec`, `client_id` |
| `test_progress` | `taktflow/test/progress` | `run_id` | `state`, `current_index`, `total`, `current_label`, `current_phase`, `elapsed_sec` |
| `test_run` | `taktflow/test/result` | `run_id` | `passed`, `failed`, `total`, `duration_sec` |
| `test_case` | `taktflow/test/result` (`results[]`) | `run_id`, `id`, `sg`, `asil`, `he` | `passed` (1/0), `duration_sec`, `label`, `injection` |
| `cloud_connector` | `taktflow/cloud/status` | | `connected` (1/0), `msgs_sent`, `msgs_buffered`, `uptime_s` |
| `xil_status` | `taktflow/xil/<world>/status` (retained) | `world` | `state`, `age_s`, `runs`, `runs_per_minute`, `simulated_hours`, `speed`, `corpus`, `workers`, outcome counts |
| `xil_coverage` | `taktflow/xil/<world>/coverage` | `world` | `features`, `findings`, `corpus`, `group_<prefix>` |
| `xil_finding` | `taktflow/xil/<world>/finding` | `world`, `hash`, `requirement`, `class` | `signature`, `message`, `count`: sent when new, when counted again, and every 60 s |

Bucket `pipeline` (7 days): Telegraf's own `internal_*` metrics (gathered, written, dropped, errors).

DTC reports use the `DTC_Broadcast` CAN message (one row per code: first and last seen, ECU source, status byte,
peak occurrence count). The gateway also publishes one `taktflow/alerts/dtc/<code>` alert per DTC episode (measurement
`dtc`; hold-off `DTC_ALERT_HOLDOFF_S`, default 60 s), which feeds the SAP QM mock and its notifications.

## Dashboards (folder Taktflow, linked from every dashboard's "Dashboards" menu)

| Dashboard | Content |
|---|---|
| Vehicle overview (home) | Link, data age, vehicle and SC state, speed, battery, lidar, anomaly; operating-mode timeline; key trends; DTC and test-run tables |
| Powertrain | Pedal sensors, torque request → echo, motor speed and phase current (with plant sensors), temperatures and derating, battery, motor flags |
| Chassis and sensing | Steering and brake command → echo → actual, servo currents, lidar range, zone and sensor status, chassis faults |
| Safety and diagnostics | SC mode, kill relay, E-stop, fault masks, ECU fault timelines, ML anomaly score and features, DTC report, SAP QM notifications, alert list |
| Control and test reports | Scenario control and E2E suite forms, lock and runner state, vehicle response, run history, pass rate, per-test verdicts by safety goal and ASIL |
| CAN signal explorer | Pick messages and signals (variables), trend them, latest values, raw frames |
| CAN bus matrix | Every decoded SIL CAN signal with its latest value, raw payload per message |
| Data pipeline health | Link, data age, forward rate, buffer, Telegraf throughput and drops, points per measurement, alert list |
| Exploration campaign | One world at a time: campaign state, data age, runs, speed, features, findings, outcomes, finding list |

Annotations on every dashboard: first sighting of each DTC (red) and finished E2E runs (blue).
The JSON files in `grafana/dashboards` are the source; provisioned dashboards are read-only in the UI.

## Exploration campaign

The campaign of `xil/` is not part of the SIL, so its publisher goes to the cloud broker itself and not through the
connector. It reads the campaign's state folder and needs `paho-mqtt`:

```
python -m xil.monitor.mqtt --state <state folder> --broker <cloud host> --cafile root-CA.pem --cert xil.crt --key xil.key
```

The certificate's CN is the user in `mosquitto.acl`: `taktflow-xil` may only write `taktflow/xil/#`. `init` of the
setup script writes it to `certs/xil/` in the state folder. The broker's certificate must name the address given with `--broker`.

The publisher only reads the state folder, so a broker that is away or refuses never touches the campaign. It says on
stderr why it has no connection (wrong or missing password, certificate, address) and keeps trying; with `--once` it
exits 1 when the broker did not confirm the messages. While the broker is away, messages wait in the publisher's memory.
They are lost if the publisher ends first, or if it reconnects to a restarted broker before Telegraf has; findings
repeat every 60 s and status is retained, so only points of the time series can be missing.

To publish on the SIL broker instead (user `xil` in `gateway/mosquitto/acl`, password in `XIL_MQTT_PASSWORD`), add that
user to the password file and `taktflow/xil/#` to `CLOUD_FORWARD_TOPICS`, so that the connector carries the topics.

## Control (Grafana → SIL)

The forms on "Control and test reports" call `/sil-api/...` on the gateway, which forwards only these paths to
`https://sil.taktflow-systems.com/api/...`: `fault/scenario/<name>`, `fault/reset`, `fault/control/{acquire,release,status}`,
`fault/scenarios`, `test/{run,stop,status,result,specs}`. Every request carries `X-Client-Id: grafana-cloud`
(`SIL_CLIENT_ID`) and never an API key, so the SIL's public limits apply: 30 control calls per minute, 3 suite runs
per 10 minutes. *Take control* holds the SIL lock for 15 minutes so website visitors cannot interfere.

## Alert rules (folder Taktflow, group taktflow-sil, evaluated every minute)

SIL to cloud link down (critical), No SIL CAN data (critical), ML anomaly score above 0.8, DTC occurring on the SIL
(an occurrence counter on DTC_Broadcast went up), Battery below 11 V, E2E test run with failures, Telegraf drops
metrics. No contact point is configured: rules show in Alerting and in the alert-list panels; add a contact point
in Grafana to get notifications.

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
5. `scripts/cloud-local-setup.sh up` builds and starts the stack, creates the `pipeline` bucket and restarts the
   services that read bind-mounted configs. Every service restarts with Docker after a reboot.

## Operate

- `scripts/cloud-local-setup.sh status`: container state, the last connector log lines, points per measurement in the
  last minute.
- Grafana: `http://<cloud host>:3000/`; anonymous visitors can view and use the control forms; sign in as `admin`
  with `GRAFANA_ADMIN_PASSWORD` from the state `.env` for alerting and administration.
- Certificates are valid for 825 days (CA 10 years); delete a leaf certificate and rerun `init` to reissue it.

## Troubleshooting

| Symptom | Check |
|---|---|
| `sil-tunnel` restarting | `docker compose -p taktflow-cloud logs sil-tunnel`: `Permission denied` = key not authorised (step 4); `Host key verification failed` = SIL host key changed, verify and refresh `tunnel/known_hosts` |
| Connector logs `Local MQTT connect failed: rc=Not authorized` | `SIL_MQTT_PASSWORD` in the state `.env` differs from the SIL host after a rotation; rerun step 3, then `up` |
| Connector logs `AWS IoT connect failed` | broker certificates: `openssl verify -CAfile certs/ca/root-CA.pem certs/device/device.crt`; broker log shows the TLS error |
| Panels empty, link UP | `docker compose -p taktflow-cloud logs telegraf` for parse or write errors; the InfluxDB token in `.env` must match the one InfluxDB was created with (first start only) |
| Control button shows `SIL 403` / `409` / `429` | 403: someone else holds the lock (wait or use the website); 409: a test run is already running; 429: SIL rate limit, retry after the shown delay |
| Control button shows `SIL 502` | `docker compose -p taktflow-cloud logs gateway`: DNS or TLS to the SIL host |
