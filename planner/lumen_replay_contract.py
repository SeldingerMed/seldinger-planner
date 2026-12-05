"""Pure version, schema, and validation contract for Lumen Phase 2 navigation replay.

Stdlib-only (reusing pure-stdlib helpers from ``planner.lumen_contract``) so
both the lightweight API server and the isolated ``.runtime/lumen-solver-runtime``
worker validate one strict contract without importing NumPy, NiBabel, Lumen,
Warp, or Newton in the API process.
"""

import hashlib
import math

from planner.lumen_contract import (
    LUMEN_SOURCE_COMMIT,
    MAX_GUIDE_RADIUS_MM,
    MAX_ROUTE_POINTS,
    MIN_GUIDE_RADIUS_MM,
    _finite_number,
    _point3,
    _validate_polyline,
    _validate_wall_error,
    encoded,
)

LUMEN_REPLAY_ALGORITHM_VERSION = "lumen-nav-replay-v1"
LUMEN_REPLAY_METHOD = "lumen_treenav_followpolicy_replay_v1"
NEWTON_SOURCE_COMMIT = "6dfe7303d9ca50f7505cac31bee9885c813d89d7"
WARP_VERSION = "1.16.0"

WIRE_PRESETS = ("auto", "micro", "0.035")
RESOLVED_WIRES = ("micro", "0.035")
WIRE_RADIUS_MM = {"micro": 0.2, "0.035": 0.45}

MIN_REPLAY_STEPS = 20
MAX_REPLAY_STEPS = 300
DEFAULT_REPLAY_STEPS = 120
MAX_STORED_FRAMES = 120
MIN_WIRE_NODES = 4
MAX_WIRE_NODES = 32
MAX_STALL_HOTSPOTS = 5
MAX_TARGET_SNAP_MM = 25.0
MAX_ENTRY_SNAP_MM = 15.0
MAX_REPLAY_INPUT_BYTES = 16384
MAX_REPLAY_OUTPUT_BYTES = 524288

PHYSICS_DISCLOSURE = (
    (
        "Simulates only the distal 30 mm of the guidewire driven kinematically at its proximal end; "
        "proximal shaft compliance and full-length torque attenuation are not modeled."
    ),
    (
        "Quasi-static settling per step with isotropic Coulomb wall friction (0.03); realistic "
        "inertia, whip, pulsatile blood flow, and deformable vessel walls are not modeled."
    ),
    (
        "Contact barrier engages 0.3 mm before wall contact; vessels narrower than about 1 mm can "
        "register wall load before geometric contact."
    ),
    (
        "Wall forces are device-referenced model units scaled to published Glidewire flexural "
        "rigidity, not clinically validated vessel injury or perforation thresholds."
    ),
)

_STALL_REASONS = frozenset(("off_route", "pullback_probe"))


def _validate_frame(frame, *, wire_nodes: int, prev_step: int, max_outcome_step: int):
    expected = {
        "step",
        "nodes_ras",
        "tip_ras",
        "action",
        "left_mm",
        "overlap_mm",
        "off_route",
        "wall_n",
        "bend_r_mm",
        "hub_deg",
        "tip_deg",
        "torque_lag_deg",
    }
    if not isinstance(frame, dict) or set(frame) != expected:
        raise ValueError("Invalid replay frame fields")
    step = frame["step"]
    if type(step) is not int or step <= prev_step or step > max_outcome_step:
        raise ValueError("Invalid or non-increasing replay frame step")
    nodes = frame["nodes_ras"]
    if not isinstance(nodes, list) or len(nodes) != wire_nodes:
        raise ValueError("Replay frame wire node count disagrees with wire_nodes")
    parsed_nodes = [_point3(pt, "wire node") for pt in nodes]
    tip = _point3(frame["tip_ras"], "tip_ras")
    if math.dist(tip, parsed_nodes[-1]) > 1e-3:
        raise ValueError("Frame tip_ras does not match final wire node")
    action = frame["action"]
    if not isinstance(action, list) or len(action) != 2:
        raise ValueError("Invalid replay frame action")
    for comp in action:
        val = _finite_number(comp, "action component")
        if not -1.0 - 1e-6 <= val <= 1.0 + 1e-6:
            raise ValueError("Out-of-range replay frame action")
    left_mm = _finite_number(frame["left_mm"], "frame left_mm")
    overlap_mm = _finite_number(frame["overlap_mm"], "frame overlap_mm")
    wall_n = _finite_number(frame["wall_n"], "frame wall_n")
    if left_mm < 0 or overlap_mm < 0 or wall_n < 0:
        raise ValueError("Negative replay frame distance, overlap, or force")
    if type(frame["off_route"]) is not bool:
        raise ValueError("Invalid frame off_route flag")
    bend_r = frame["bend_r_mm"]
    if bend_r is not None:
        bend_val = _finite_number(bend_r, "frame bend_r_mm")
        if bend_val <= 0:
            raise ValueError("Frame bend_r_mm must be positive")
    hub_deg = _finite_number(frame["hub_deg"], "frame hub_deg")
    tip_deg = _finite_number(frame["tip_deg"], "frame tip_deg")
    torque_lag_deg = _finite_number(frame["torque_lag_deg"], "frame torque_lag_deg")
    if torque_lag_deg < 0 or abs(torque_lag_deg - round(abs(hub_deg - tip_deg), 1)) > 0.15:
        raise ValueError("Frame torque_lag_deg disagrees with hub_deg and tip_deg")
    return step


def _validate_outcome(outcome, *, max_steps: int, frames: list[dict]):
    expected = {
        "reached",
        "diverged",
        "steps",
        "left_mm",
        "max_overlap_mm",
        "peak_wall_force_n",
        "tightest_bend_mm",
        "off_route_steps",
        "stall_count",
        "max_torque_lag_deg",
    }
    if not isinstance(outcome, dict) or set(outcome) != expected:
        raise ValueError("Invalid replay outcome fields")
    reached = outcome["reached"]
    diverged = outcome["diverged"]
    if type(reached) is not bool or type(diverged) is not bool:
        raise ValueError("Invalid outcome boolean flags")
    if reached and diverged:
        raise ValueError("Replay outcome cannot be both reached and diverged")
    steps = outcome["steps"]
    if type(steps) is not int or not 0 <= steps <= max_steps:
        raise ValueError("Invalid outcome step count")
    if frames[-1]["step"] != steps:
        raise ValueError("Final frame step does not match outcome steps")

    left_mm = _finite_number(outcome["left_mm"], "outcome left_mm")
    if left_mm < 0 or abs(left_mm - frames[-1]["left_mm"]) > 1e-2:
        raise ValueError("Outcome left_mm disagrees with final frame")

    max_overlap = _finite_number(outcome["max_overlap_mm"], "outcome max_overlap_mm")
    frame_max_overlap = max(float(f["overlap_mm"]) for f in frames)
    if max_overlap < 0 or abs(max_overlap - frame_max_overlap) > 1e-3:
        raise ValueError("Outcome max_overlap_mm disagrees with stored frames")

    peak_wall = _finite_number(outcome["peak_wall_force_n"], "outcome peak_wall_force_n")
    frame_peak_wall = max(float(f["wall_n"]) for f in frames)
    if peak_wall < 0 or abs(peak_wall - frame_peak_wall) > 1e-5:
        raise ValueError("Outcome peak_wall_force_n disagrees with stored frames")

    bends = [float(f["bend_r_mm"]) for f in frames if f["bend_r_mm"] is not None]
    tightest = outcome["tightest_bend_mm"]
    if not bends:
        if tightest is not None:
            raise ValueError("Outcome tightest_bend_mm set when no frame has bend_r_mm")
    else:
        if tightest is None:
            raise ValueError("Outcome tightest_bend_mm missing despite bent frames")
        tightest_val = _finite_number(tightest, "outcome tightest_bend_mm")
        if tightest_val <= 0 or abs(tightest_val - min(bends)) > 1e-2:
            raise ValueError("Outcome tightest_bend_mm disagrees with stored frames")

    off_route_steps = outcome["off_route_steps"]
    stored_off_route = sum(1 for f in frames if f["off_route"])
    if (
        type(off_route_steps) is not int
        or off_route_steps < stored_off_route
        or off_route_steps > steps + 1
    ):
        raise ValueError("Invalid outcome off_route_steps")

    stall_count = outcome["stall_count"]
    if type(stall_count) is not int or not 0 <= stall_count <= steps:
        raise ValueError("Invalid outcome stall_count")

    max_lag = _finite_number(outcome["max_torque_lag_deg"], "outcome max_torque_lag_deg")
    frame_max_lag = max(float(f["torque_lag_deg"]) for f in frames)
    if max_lag < 0 or abs(max_lag - frame_max_lag) > 0.15:
        raise ValueError("Outcome max_torque_lag_deg disagrees with stored frames")


def _validate_hotspots(hotspots, *, outcome: dict, frame_by_step: dict[int, dict]):
    expected = {"peak_wall_force", "tightest_bend", "stalls"}
    if not isinstance(hotspots, dict) or set(hotspots) != expected:
        raise ValueError("Invalid replay hotspots section")

    peak_wf = hotspots["peak_wall_force"]
    if outcome["peak_wall_force_n"] == 0.0:
        if peak_wf is not None:
            raise ValueError("peak_wall_force hotspot present despite zero peak wall force")
    else:
        if not isinstance(peak_wf, dict) or set(peak_wf) != {"step", "point_ras", "wall_n"}:
            raise ValueError("Invalid peak_wall_force hotspot")
        step = peak_wf["step"]
        if type(step) is not int or step not in frame_by_step:
            raise ValueError("peak_wall_force hotspot step not present in stored frames")
        _point3(peak_wf["point_ras"], "peak_wall_force point_ras")
        wall_n = _finite_number(peak_wf["wall_n"], "peak_wall_force wall_n")
        if (
            abs(wall_n - outcome["peak_wall_force_n"]) > 1e-5
            or abs(wall_n - frame_by_step[step]["wall_n"]) > 1e-5
        ):
            raise ValueError("peak_wall_force hotspot disagrees with outcome or frame")

    tight_b = hotspots["tightest_bend"]
    if outcome["tightest_bend_mm"] is None:
        if tight_b is not None:
            raise ValueError("tightest_bend hotspot present when outcome tightest_bend_mm is null")
    else:
        if not isinstance(tight_b, dict) or set(tight_b) != {"step", "point_ras", "bend_r_mm"}:
            raise ValueError("Invalid tightest_bend hotspot")
        step = tight_b["step"]
        if type(step) is not int or step not in frame_by_step:
            raise ValueError("tightest_bend hotspot step not present in stored frames")
        _point3(tight_b["point_ras"], "tightest_bend point_ras")
        bend_r = _finite_number(tight_b["bend_r_mm"], "tightest_bend bend_r_mm")
        frame_bend = frame_by_step[step]["bend_r_mm"]
        if (
            frame_bend is None
            or abs(bend_r - outcome["tightest_bend_mm"]) > 1e-2
            or abs(bend_r - frame_bend) > 1e-2
        ):
            raise ValueError("tightest_bend hotspot disagrees with outcome or frame")

    stalls = hotspots["stalls"]
    if not isinstance(stalls, list) or len(stalls) > MAX_STALL_HOTSPOTS:
        raise ValueError("Invalid stall hotspots list")
    if outcome["stall_count"] < len(stalls):
        raise ValueError("outcome stall_count is smaller than reported stall hotspots")
    if outcome["stall_count"] <= MAX_STALL_HOTSPOTS and len(stalls) != outcome["stall_count"]:
        raise ValueError("Reported stall hotspot count disagrees with outcome stall_count")
    prev_step = -1
    for entry in stalls:
        if not isinstance(entry, dict) or set(entry) != {"step", "point_ras", "reason", "left_mm"}:
            raise ValueError("Invalid stall hotspot entry")
        step = entry["step"]
        if type(step) is not int or step <= prev_step or step not in frame_by_step:
            raise ValueError("Invalid or non-increasing stall hotspot step")
        prev_step = step
        _point3(entry["point_ras"], "stall point_ras")
        if entry["reason"] not in _STALL_REASONS:
            raise ValueError("Invalid stall hotspot reason")
        left_mm = _finite_number(entry["left_mm"], "stall left_mm")
        if abs(left_mm - frame_by_step[step]["left_mm"]) > 1e-2:
            raise ValueError("Stall hotspot left_mm disagrees with stored frame")


def validate_nav_replay_result(value, job):
    """Strictly verify a Lumen Phase 2 navigation replay payload against its job."""
    job_sha256 = hashlib.sha256(encoded(job).encode()).hexdigest()
    if not isinstance(value, dict) or value.get("job_sha256") != job_sha256:
        raise ValueError("Lumen replay result does not match the submitted job")
    if len(encoded(value).encode()) > MAX_REPLAY_OUTPUT_BYTES:
        raise ValueError("Lumen replay output exceeds its size bound")

    expected = {
        "job_sha256",
        "method",
        "lumen_commit",
        "newton_commit",
        "warp_version",
        "clinical_validation",
        "device_calibrated",
        "operator_confirmation_required",
        "spatial_units",
        "coordinate_system",
        "grid_shape",
        "tree_cache_hit",
        "wall_error_mm",
        "target_ras",
        "snapped_target_ras",
        "target_snap_distance_mm",
        "entry_source",
        "entry_ras",
        "wire_start_ras",
        "guide_mode",
        "guide_radius_mm",
        "wire_requested",
        "wire_resolved",
        "device_radius_mm",
        "wire_nodes",
        "dt_s",
        "max_steps",
        "route_length_mm",
        "route_polyline_ras",
        "outcome",
        "hotspots",
        "frames",
        "physics_disclosure",
    }
    if set(value) != expected:
        raise ValueError("Invalid Lumen navigation replay result fields")
    if (
        value["method"] != LUMEN_REPLAY_METHOD
        or value["lumen_commit"] != LUMEN_SOURCE_COMMIT
        or value["newton_commit"] != NEWTON_SOURCE_COMMIT
        or value["warp_version"] != WARP_VERSION
        or value["clinical_validation"] is not False
        or value["device_calibrated"] is not False
        or value["operator_confirmation_required"] is not True
        or value["spatial_units"] != "mm"
        or value["coordinate_system"] != "RAS"
        or value["physics_disclosure"] != list(PHYSICS_DISCLOSURE)
    ):
        raise ValueError("Invalid Lumen replay provenance, validation flags, or physics disclosure")

    shape = value["grid_shape"]
    if (
        not isinstance(shape, list)
        or len(shape) != 3
        or any(type(n) is not int or not 1 <= n <= 2048 for n in shape)
    ):
        raise ValueError("Invalid grid_shape")
    if type(value["tree_cache_hit"]) is not bool:
        raise ValueError("Invalid tree_cache_hit")
    _validate_wall_error(value["wall_error_mm"])

    params = job["parameters"]
    target_pt = _point3(value["target_ras"], "target_ras")
    req_target = _point3(params["target_ras"], "requested target_ras")
    if math.dist(target_pt, req_target) > 1e-3:
        raise ValueError("Replay target_ras does not match requested target_ras")
    snapped_target = _point3(value["snapped_target_ras"], "snapped_target_ras")
    snap_distance = _finite_number(value["target_snap_distance_mm"], "target_snap_distance_mm")
    if (
        snap_distance < 0
        or snap_distance > MAX_TARGET_SNAP_MM + 1e-3
        or abs(snap_distance - math.dist(target_pt, snapped_target)) > 1e-3
    ):
        raise ValueError("target_snap_distance_mm disagrees with target and snapped target")

    expected_entry_source = "operator" if params.get("entry_ras") is not None else "auto_caudal"
    if value["entry_source"] != expected_entry_source:
        raise ValueError("Replay entry_source disagrees with request parameters")
    entry_pt = _point3(value["entry_ras"], "entry_ras")
    if params.get("entry_ras") is not None:
        req_entry = _point3(params["entry_ras"], "requested entry_ras")
        if math.dist(entry_pt, req_entry) > MAX_ENTRY_SNAP_MM + 1e-3:
            raise ValueError("Replay entry_ras exceeds snap tolerance from requested entry_ras")
    wire_start = _point3(value["wire_start_ras"], "wire_start_ras")

    req_guide = params.get("guide_radius_mm")
    expected_guide_mode = "auto" if req_guide is None else "explicit_mm"
    if value["guide_mode"] != expected_guide_mode:
        raise ValueError("Replay guide_mode disagrees with request parameters")
    guide_r = value["guide_radius_mm"]
    if guide_r is not None:
        gr_val = _finite_number(guide_r, "guide_radius_mm")
        if not MIN_GUIDE_RADIUS_MM <= gr_val <= MAX_GUIDE_RADIUS_MM:
            raise ValueError("Out-of-range guide_radius_mm")
        if req_guide is not None and not math.isclose(gr_val, float(req_guide), abs_tol=1e-6):
            raise ValueError("guide_radius_mm disagrees with requested radius")
    elif expected_guide_mode == "explicit_mm":
        raise ValueError("explicit_mm guide_mode requires guide_radius_mm")

    req_wire = params["wire"]
    if req_wire not in WIRE_PRESETS or value["wire_requested"] != req_wire:
        raise ValueError("Invalid or mismatched wire_requested")
    resolved_wire = value["wire_resolved"]
    if resolved_wire not in RESOLVED_WIRES:
        raise ValueError("Invalid wire_resolved")
    if req_wire != "auto" and resolved_wire != req_wire:
        raise ValueError("wire_resolved disagrees with explicit wire_requested")
    dev_r = _finite_number(value["device_radius_mm"], "device_radius_mm")
    if not math.isclose(dev_r, WIRE_RADIUS_MM[resolved_wire], abs_tol=1e-6):
        raise ValueError("device_radius_mm disagrees with wire_resolved")

    wire_nodes = value["wire_nodes"]
    if type(wire_nodes) is not int or not MIN_WIRE_NODES <= wire_nodes <= MAX_WIRE_NODES:
        raise ValueError("Invalid wire_nodes")
    dt_s = _finite_number(value["dt_s"], "dt_s")
    if not 0.0 < dt_s <= 1.0:
        raise ValueError("Invalid dt_s")

    req_max_steps = params["max_steps"]
    if (
        type(req_max_steps) is not int
        or not MIN_REPLAY_STEPS <= req_max_steps <= MAX_REPLAY_STEPS
        or value["max_steps"] != req_max_steps
    ):
        raise ValueError("Invalid or mismatched max_steps")

    route_len = _finite_number(value["route_length_mm"], "route_length_mm")
    if route_len <= 0:
        raise ValueError("route_length_mm must be positive")
    route_poly = _validate_polyline(
        value["route_polyline_ras"],
        min_points=2,
        max_points=MAX_ROUTE_POINTS,
        label="route_polyline_ras",
    )
    if (
        math.dist(route_poly[0], wire_start) > 1e-2
        or math.dist(route_poly[-1], snapped_target) > 1e-2
    ):
        raise ValueError(
            "route_polyline_ras endpoints disagree with wire_start_ras and snapped target"
        )

    frames = value["frames"]
    if not isinstance(frames, list) or not 1 <= len(frames) <= MAX_STORED_FRAMES:
        raise ValueError("Invalid replay frame count")
    if not isinstance(value["outcome"], dict) or type(value["outcome"].get("steps")) is not int:
        raise ValueError("Invalid replay outcome steps")
    outcome_steps = value["outcome"]["steps"]
    if not 0 <= outcome_steps <= req_max_steps:
        raise ValueError("Outcome steps exceed max_steps")

    prev_step = -1
    frame_by_step: dict[int, dict] = {}
    for frame in frames:
        step = _validate_frame(
            frame,
            wire_nodes=wire_nodes,
            prev_step=prev_step,
            max_outcome_step=outcome_steps,
        )
        frame_by_step[step] = frame
        prev_step = step
    if frames[0]["step"] != 0:
        raise ValueError("Replay frames must start at step 0")

    _validate_outcome(value["outcome"], max_steps=req_max_steps, frames=frames)
    _validate_hotspots(value["hotspots"], outcome=value["outcome"], frame_by_step=frame_by_step)
    return value
