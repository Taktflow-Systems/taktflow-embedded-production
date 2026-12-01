# Gateway Lookups Used Signal Names the Decoder Never Produces

## 2026-12-01

**Context**: The self-hosted cloud showed `vehicle/telemetry` with battery 0.0 V and state UNKNOWN while the CAN bus carried 12.6 V and RUN, and no DTC alert ever reached `taktflow/alerts/dtc/*` (so the SAP QM mock never created a notification), although `DTC_Broadcast` carried 0xE301 during the overcurrent test.

**Mistake**: `gateway/can_gateway/mqtt_publisher.py` looked up `DTC_Number`, `Battery_Status/BatteryVoltage_mV` and `Vehicle_State/State`. The DBC names every signal with its message prefix (`DTC_Broadcast_Number`, `Battery_Status_BatteryVoltage_mV`, `Vehicle_State_Mode`), and the decoder runs with `decode_choices=False`, so every lookup fell back to its default. No test exercised the publisher with real decoded names, so the defaults looked like valid idle values.

**Fix**: `signal_value()` and `_latest_signal()` read `<message>_<name>` first and the bare name second; the vehicle state is named from the `VAL_ 256 Vehicle_State_Mode` table. `DTC_Broadcast` repeats a stored DTC on every frame, so the alert is now sent once per DTC episode (first sighting, or reappearance after `DTC_ALERT_HOLDOFF_S`, default 60 s); otherwise the SAP mock would create a notification and an 8D report file per frame. Tests: `gateway/tests/test_mqtt_publisher_keys.py`, including a contract check of every name against `taktflow_vehicle.dbc`.

**Principle**: A lookup with a default hides a wrong key. Test consumers of decoded data with names taken from the DBC itself, and make a missing key fail the test instead of returning the default.
