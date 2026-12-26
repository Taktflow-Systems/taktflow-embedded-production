# SPDX-License-Identifier: Apache-2.0
"""What campaigns found: a fixed finding must not show its signature again, an open one must still show it."""

import os
import sys
from pathlib import Path

import pytest

from xil.contract import Status
from xil.explore.report import known_as, known_findings
from xil.scenario import load
from xil.world import World, load_manifest

PROFILE = Path(__file__).resolve().parents[1] / "profiles" / "zonal_vehicle"
FOUND = PROFILE / "scenarios" / "found"
ECUS = os.environ.get("XIL_ECUS", "")

# scenario -> the signature it was found by
FIXED = {
    "battery-low-late-brake": "drive_torque_lost",
    "battery-message-flooded": "state_transitions:RUN>LIMP",
    "brake-commands-flooded": "no_brake_without_command",
    "brake-open-until-the-first-command": "brake_with_open_relay",
    "brake-released-by-a-restarted-cvc": "brake_with_open_relay",
    "brake-fault-behind-a-late-state": "brake_fault_event_reaction",
    "brake-fault-event": "brake_fault_event_reaction",
    "derating-message-lost": "derating_degrades_state",
    "forged-state-and-estop": "emergency_stop_request:not_latched",
    "forged-state-motor-off": "drive_torque_lost",
    "heartbeat-lost-after-sc-restart": "rzc_heartbeat_loss",
    "hot-motor-without-cvc": "derating_degrades_state",
    "injector-behind-a-flood": "cycle_time:Brake_Command",
    "lidar-out-of-range": "obstacle_braking",
    "obstacle-behind-a-lost-lidar-message": "no_collision",
    "obstacle-with-open-relay": "obstacle_braking",
    "overlapping-delays": "cycle_time:Brake_Status",
    "recovery-to-init": "state_transitions:SAFE_STOP>INIT",
    "replayed-state-and-brake-fault": "brake_fault_reaction",
    "rolling-faster-than-the-signal": "motor_speed_agrees",
    "sc-restart-onto-a-short": "relay_closed_onto_current",
    "sensors-silent-after-a-freeze": "cycle_time:Lidar_Distance",
    "shorted-switch-at-low-torque": "current_within_request",
    "shorted-switch-without-current-message": "overcurrent_cutoff",
    "steering-fault-stays": "state_transitions:SAFE_STOP>INIT",
}
OPEN = {
    "lidar-reads-too-far": "obstacle_braking",
    "lidar-reads-too-near": "no_brake_without_command",
    "temperature-sensors-read-too-low": "derating_degrades_state",
}

needs_ecus = pytest.mark.skipif(not (sys.platform.startswith("linux") and ECUS and Path(ECUS, "cvc").is_file()),
                                reason="needs Linux and XIL_ECUS with the seven ECU programs")


def failures(path):
    scenario = load(path)
    with World(load_manifest(PROFILE / "worlds" / "sil.yaml")) as world:
        result = world.run(scenario)
    return scenario, {verdict.signature for verdict in result.verdicts if verdict.status is Status.FAIL}


def is_known(scenario, signature):
    stimuli = [(step.stimulus.action, dict(step.stimulus.args)) for step in scenario.steps]
    return known_as({"signature": signature, "stimuli": [stimuli]}, known_findings(PROFILE / "known-findings.yaml")) == "yes"


def test_every_scenario_names_its_finding():
    assert sorted(path.stem for path in FOUND.glob("*.yaml")) == sorted(FIXED)
    assert sorted(path.stem for path in (FOUND / "open").glob("*.yaml")) == sorted(OPEN)


@needs_ecus
@pytest.mark.parametrize("name", FIXED)
def test_a_fixed_finding_stays_fixed(name):
    _, signatures = failures(FOUND / f"{name}.yaml")
    assert FIXED[name] not in signatures
    assert signatures <= set(known_findings(PROFILE / "known-findings.yaml"))


@needs_ecus
@pytest.mark.parametrize("name", OPEN)
def test_an_open_finding_still_shows_and_is_known(name):
    """One that passes is solved: move its scenario up and take its row from the list."""
    scenario, signatures = failures(FOUND / "open" / f"{name}.yaml")
    assert OPEN[name] in signatures and all(is_known(scenario, signature) for signature in signatures), signatures


@pytest.mark.parametrize("action, args, signature", [
    ("plant.steer_stuck", {"deg": -45}, "state_transitions:SAFE_STOP>INIT"),  # R30, the CVC drives on without steering
    ("node.restart", {"node": "sc"}, "uncommanded_current"),  # R28, a restarted SC does not see a lost heartbeat
    ("bus.drop", {"id": 0x360}, "overcurrent_cutoff"),
    ("node.restart", {"node": "sc"}, "relay_closed_onto_short"),
    ("plant.sensor_bias", {"sensor": "lidar_distance_cm", "offset": 1500}, "obstacle_braking"),  # TSR-020 range check
    ("plant.sensor_bias", {"sensor": "lidar_distance_cm", "offset": 800}, "no_brake_without_command"),
    ("node.restart", {"node": "cvc"}, "no_brake_without_command"),
    ("plant.sensor_bias", {"sensor": "motor_temp_dc", "offset": 500}, "derating_degrades_state"),
    ("bus.drop", {"id": 0x302}, "derating_degrades_state"),
    ("plant.sensor_bias", {"sensor": "lidar_distance_cm"}, "uncommanded_current")])
def test_the_list_does_not_hide_what_was_fixed(action, args, signature):
    causes = {"overcurrent_cutoff": "plant.overcurrent", "uncommanded_current": "plant.creep_current"}
    stimuli = [(action, args), *([(causes[signature], {})] if signature in causes else [])]
    known = known_findings(PROFILE / "known-findings.yaml")
    assert known_as({"signature": signature, "stimuli": [stimuli]}, known) != "yes"
    assert known_as({"signature": "brake_with_open_relay", "stimuli": [[("driver.pedal", {"pct": 20})]]}, known) != "yes"
