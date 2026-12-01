"""mqtt_publisher reads decoded signals by their real (message-prefixed) names."""

import json
import os
import re
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from can_gateway import mqtt_publisher  # noqa: E402
from can_gateway.mqtt_publisher import VEHICLE_STATE_NAMES, MqttPublisher, signal_value  # noqa: E402

DBC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "taktflow_vehicle.dbc")


class FakeClient:
    def __init__(self):
        self.published = []

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload))

    def topics(self, prefix):
        return [(t, p) for t, p in self.published if t.startswith(prefix)]


def make_publisher():
    pub = MqttPublisher()
    pub._client = FakeClient()
    pub._connected = True
    pub._MIN_PUBLISH_INTERVAL = 0.0
    return pub


def dtc_frame(number, occurrence=1, status=13, ecu=3):
    return {
        "DTC_Broadcast_Number": number, "DTC_Broadcast_Status": status, "DTC_Broadcast_ECU_Source": ecu,
        "DTC_Broadcast_OccurrenceCount": occurrence, "DTC_Broadcast_FreezeFrame0": 7, "DTC_Broadcast_FreezeFrame1": 8,
    }


class SignalValueTest(unittest.TestCase):
    def test_prefixed_name_wins(self):
        self.assertEqual(signal_value({"Battery_Status_Level": 2, "Level": 9}, "Battery_Status", "Level"), 2)

    def test_bare_name_still_accepted(self):
        self.assertEqual(signal_value({"DTC_Number": 5}, "X", "DTC_Number"), 5)

    def test_default_when_missing(self):
        self.assertEqual(signal_value({}, "X", "Y", 42), 42)


class TelemetryAggregateTest(unittest.TestCase):
    def test_aggregate_uses_decoded_names(self):
        pub = make_publisher()
        pub.publish_signals("Battery_Status", {"Battery_Status_BatteryVoltage_mV": 12600})
        pub.publish_signals("Motor_Status", {"Motor_Status_MotorSpeed_RPM": 1999})
        pub.publish_signals("Vehicle_State", {"Vehicle_State_Mode": 1})
        pub._last_telemetry_time = 0.0
        pub.publish_telemetry_aggregate()
        payload = json.loads(pub._client.topics("vehicle/telemetry")[-1][1])
        self.assertEqual(payload["battery_voltage_v"], 12.6)
        self.assertEqual(payload["motor_speed_rpm"], 1999)
        self.assertEqual(payload["vehicle_state"], "RUN")

    def test_unknown_mode_reported_as_unknown(self):
        pub = make_publisher()
        pub.publish_signals("Vehicle_State", {"Vehicle_State_Mode": 99})
        pub._last_telemetry_time = 0.0
        pub.publish_telemetry_aggregate()
        self.assertEqual(json.loads(pub._client.topics("vehicle/telemetry")[-1][1])["vehicle_state"], "UNKNOWN")


class DtcAlertTest(unittest.TestCase):
    def test_alert_carries_decoded_fields(self):
        pub = make_publisher()
        pub.publish_signals("DTC_Broadcast", dtc_frame(0xE301, occurrence=4))
        topic, payload = pub._client.topics("taktflow/alerts/dtc/")[0]
        alert = json.loads(payload)
        self.assertEqual(topic, "taktflow/alerts/dtc/0x00E301")
        self.assertEqual((alert["dtc"], alert["status"], alert["ecu_source"], alert["occurrence"]), ("0x00E301", 13, 3, 4))
        self.assertEqual(alert["freeze_frame"], [7, 8, 0])
        self.assertEqual(len(pub._client.topics("vehicle/dtc/new")), 1)

    def test_one_alert_per_episode_not_per_frame(self):
        pub = make_publisher()
        for occ in range(1, 50):
            pub.publish_signals("DTC_Broadcast", dtc_frame(0xE301, occurrence=occ))
        self.assertEqual(len(pub._client.topics("taktflow/alerts/dtc/")), 1)

    def test_codes_are_independent(self):
        pub = make_publisher()
        for code in (0xE301, 0xE101, 0xE301, 0xE101):
            pub.publish_signals("DTC_Broadcast", dtc_frame(code))
        self.assertEqual(sorted(t for t, _ in pub._client.topics("taktflow/alerts/dtc/")),
                         ["taktflow/alerts/dtc/0x00E101", "taktflow/alerts/dtc/0x00E301"])

    def test_reappearance_after_holdoff_is_a_new_episode(self):
        pub = make_publisher()
        with mock.patch.object(mqtt_publisher.time, "monotonic", side_effect=[0.0, 1.0, 2.0, 1000.0, 1001.0]):
            pub.publish_signals("DTC_Broadcast", dtc_frame(0xE301))
            pub.publish_signals("DTC_Broadcast", dtc_frame(0xE301))
        self.assertEqual(len(pub._client.topics("taktflow/alerts/dtc/")), 2)

    def test_zero_number_is_no_dtc(self):
        pub = make_publisher()
        pub.publish_signals("DTC_Broadcast", dtc_frame(0))
        self.assertEqual(pub._client.topics("taktflow/alerts/dtc/"), [])


class DbcContractTest(unittest.TestCase):
    def test_state_names_match_the_dbc_value_table(self):
        with open(DBC, encoding="utf-8") as fh:
            line = next(l for l in fh if re.match(r"VAL_ 256 Vehicle_State_Mode ", l))
        table = {int(k): v for k, v in re.findall(r'(\d+) "([^"]+)"', line)}
        self.assertEqual(table, VEHICLE_STATE_NAMES)

    def test_signals_read_by_the_publisher_exist(self):
        with open(DBC, encoding="utf-8") as fh:
            names = set(re.findall(r"^\s*SG_ (\w+)", fh.read(), re.M))
        for sig in ("Battery_Status_BatteryVoltage_mV", "Motor_Status_MotorSpeed_RPM", "Vehicle_State_Mode",
                    "DTC_Broadcast_Number", "DTC_Broadcast_Status", "DTC_Broadcast_ECU_Source",
                    "DTC_Broadcast_OccurrenceCount", "DTC_Broadcast_FreezeFrame0"):
            self.assertIn(sig, names)


if __name__ == "__main__":
    unittest.main()
