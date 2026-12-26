"""SD-26: DTC_Broadcast carries the 24 bit trouble code in bytes 0 to 2, most significant byte first."""

import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fault_inject import scenarios  # noqa: E402
from godot_bridge import bridge  # noqa: E402


class DtcBroadcast24Bit(unittest.TestCase):
    def test_injected_frame_keeps_the_high_byte(self):
        frame = scenarios._dtc_frame(0xC20A5B, ecu_source=3)
        self.assertEqual(frame[:3], bytes([0xC2, 0x0A, 0x5B]))

    def test_godot_bridge_reads_the_full_code(self):
        car = bridge.CarBridge.__new__(bridge.CarBridge)
        car.car_index = 0
        car.active_dtcs = []
        frame = bytes([0xC2, 0x0A, 0x5B, 0x09, 0x01, 0x01, 0, 0])
        car._handle_can_rx(types.SimpleNamespace(arbitration_id=0x500, data=frame))
        self.assertEqual(car.active_dtcs, ["0xC20A5B"])


if __name__ == "__main__":
    unittest.main()
