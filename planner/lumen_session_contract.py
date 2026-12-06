"""Pure version, schema, and validation contract for Lumen Phase 3 interactive navigation.

Stdlib-only (reusing pure-stdlib helpers from ``planner.lumen_contract``,
``planner.lumen_replay_contract``, and ``planner.carm_geometry``) so both the
lightweight API server and the isolated ``.runtime/lumen-solver-runtime``
session worker enforce one contract without importing NumPy, NiBabel, Lumen,
Warp, or Newton in the API process.
"""

import base64
import binascii
import hashlib
import math

from planner.carm_geometry import angle_label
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
from planner.lumen_replay_contract import (
    MAX_ENTRY_SNAP_MM,
    MAX_TARGET_SNAP_MM,
    MAX_WIRE_NODES,
    MIN_WIRE_NODES,
    NEWTON_SOURCE_COMMIT,
    PHYSICS_DISCLOSURE,
    RESOLVED_WIRES,
    WARP_VERSION,
    WIRE_PRESETS,
    WIRE_RADIUS_MM,
)

LUMEN_SESSION_ALGORITHM_VERSION = "lumen-nav-session-v1"
LUMEN_SESSION_METHOD = "lumen_treenav_interactive_session_v1"

MAX_ADVANCE_MM = 20.0
MAX_ROTATE_DEG = 180.0
MIN_LAO_DEG = -90.0
MAX_LAO_DEG = 90.0
MIN_CRA_DEG = -45.0
MAX_CRA_DEG = 45.0
MIN_FIELD_MM = 20.0
MAX_FIELD_MM = 400.0

MIN_SESSION_MAX_STEPS = 40
MAX_SESSION_MAX_STEPS = 400
DEFAULT_SESSION_MAX_STEPS = 200
FLUORO_IMAGE_SIZE = 320

MAX_SESSION_REQUEST_BYTES = 16384
MAX_SESSION_RESPONSE_BYTES = 262144
MAX_FLUORO_PNG_BYTES = 196608

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def _validate_view(view):
    expected = {"lao_deg", "cra_deg", "field_mm", "angle_label"}
    if not isinstance(view, dict) or set(view) != expected:
        raise ValueError("Invalid interactive C-arm view fields")
    lao = _finite_number(view["lao_deg"], "view.lao_deg")
    cra = _finite_number(view["cra_deg"], "view.cra_deg")
    field_mm = _finite_number(view["field_mm"], "view.field_mm")
    if not MIN_LAO_DEG <= lao <= MAX_LAO_DEG:
        raise ValueError("Out-of-range view.lao_deg")
    if not MIN_CRA_DEG <= cra <= MAX_CRA_DEG:
        raise ValueError("Out-of-range view.cra_deg")
    if not MIN_FIELD_MM <= field_mm <= MAX_FIELD_MM:
        raise ValueError("Out-of-range view.field_mm")
    if view["angle_label"] != angle_label(lao, cra):
        raise ValueError("view.angle_label does not match view angles")


def _validate_fluoro_png(raw_b64, *, required: bool):
    if raw_b64 is None:
        if required:
            raise ValueError("Missing fluoroscopy PNG frame")
        return
    if not isinstance(raw_b64, str) or not raw_b64 or len(raw_b64) > MAX_FLUORO_PNG_BYTES * 2:
        raise ValueError("Invalid fluoroscopy PNG base64 string")
    try:
        decoded = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError("Malformed fluoroscopy PNG base64") from None
    if not len(_PNG_SIGNATURE) < len(decoded) <= MAX_FLUORO_PNG_BYTES:
        raise ValueError("Fluoroscopy PNG byte size out of bounds")
    if not decoded.startswith(_PNG_SIGNATURE):
        raise ValueError("Fluoroscopy payload is not a valid PNG image")


def validate_session_snapshot(value, job):
    """Strictly verify a Lumen Phase 3 interactive navigation snapshot against its job."""
    job_sha256 = hashlib.sha256(encoded(job).encode()).hexdigest()
    if not isinstance(value, dict) or value.get("job_sha256") != job_sha256:
        raise ValueError("Lumen session snapshot does not match the submitted job")
    if len(encoded(value).encode()) > MAX_SESSION_RESPONSE_BYTES:
        raise ValueError("Lumen session snapshot exceeds its size bound")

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
        "max_steps",
        "route_length_mm",
        "route_polyline_ras",
        "done",
        "reached",
        "diverged",
        "ended_by",
        "claimed_reached",
        "false_claim",
        "step",
        "command_count",
        "wire_fed_mm",
        "left_mm",
        "progress",
        "overlap_mm",
        "max_overlap_mm",
        "wall_n",
        "peak_wall_force_n",
        "bend_r_mm",
        "tightest_bend_mm",
        "hub_deg",
        "tip_deg",
        "torque_lag_deg",
        "max_torque_lag_deg",
        "off_route",
        "nodes_ras",
        "tip_ras",
        "view",
        "fluoro_png_base64",
        "last_message",
        "physics_disclosure",
    }
    if set(value) != expected:
        raise ValueError("Invalid Lumen interactive session snapshot fields")
    if (
        value["method"] != LUMEN_SESSION_METHOD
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
        raise ValueError(
            "Invalid Lumen session provenance, validation flags, or physics disclosure"
        )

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
        raise ValueError("Session target_ras does not match requested target_ras")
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
        raise ValueError("Session entry_source disagrees with request parameters")
    entry_pt = _point3(value["entry_ras"], "entry_ras")
    if params.get("entry_ras") is not None:
        # entry_ras stores the snapped vascular-tree node position bounded by MAX_ENTRY_SNAP_MM
        # in InteractiveNavSession.__init__, mirroring planner.lumen_replay_contract.
        req_entry = _point3(params["entry_ras"], "requested entry_ras")
        if math.dist(entry_pt, req_entry) > MAX_ENTRY_SNAP_MM + 1e-3:
            raise ValueError("Session entry_ras exceeds snap tolerance from requested entry_ras")
    wire_start = _point3(value["wire_start_ras"], "wire_start_ras")

    req_guide = params.get("guide_radius_mm")
    expected_guide_mode = "auto" if req_guide is None else "explicit_mm"
    if value["guide_mode"] != expected_guide_mode:
        raise ValueError("Session guide_mode disagrees with request parameters")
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

    req_max_steps = params["max_steps"]
    if (
        type(req_max_steps) is not int
        or not MIN_SESSION_MAX_STEPS <= req_max_steps <= MAX_SESSION_MAX_STEPS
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

    done = value["done"]
    reached = value["reached"]
    diverged = value["diverged"]
    false_claim = value["false_claim"]
    off_route = value["off_route"]
    if any(type(flag) is not bool for flag in (done, reached, diverged, false_claim, off_route)):
        raise ValueError("Invalid boolean state flags")
    if reached and diverged:
        raise ValueError("Session cannot be both reached and diverged")
    ended_by = value["ended_by"]
    claimed = value["claimed_reached"]
    if not done:
        if reached or diverged or ended_by is not None or claimed is not None or false_claim:
            raise ValueError(
                "Active session cannot carry terminal ending, reached, diverged, or claim fields"
            )
    else:
        if not isinstance(ended_by, str) or not 1 <= len(ended_by) <= 64:
            raise ValueError("Completed session requires ended_by reason")
        if claimed is not None and type(claimed) is not bool:
            raise ValueError("Invalid claimed_reached value")
        if false_claim != (bool(claimed) and not reached):
            raise ValueError("false_claim disagrees with claimed_reached and reached")

    step = value["step"]
    cmd_count = value["command_count"]
    if type(step) is not int or not 0 <= step <= req_max_steps:
        raise ValueError("Invalid session step count")
    if type(cmd_count) is not int or cmd_count < 0:
        raise ValueError("Invalid session command_count")

    _finite_number(value["wire_fed_mm"], "wire_fed_mm")
    left_mm = _finite_number(value["left_mm"], "left_mm")
    progress = _finite_number(value["progress"], "progress")
    overlap_mm = _finite_number(value["overlap_mm"], "overlap_mm")
    max_overlap_mm = _finite_number(value["max_overlap_mm"], "max_overlap_mm")
    wall_n = _finite_number(value["wall_n"], "wall_n")
    peak_wall_n = _finite_number(value["peak_wall_force_n"], "peak_wall_force_n")
    if (
        left_mm < 0
        or not 0.0 <= progress <= 1.0
        or overlap_mm < 0
        or max_overlap_mm + 1e-6 < overlap_mm
        or wall_n < 0
        or peak_wall_n + 1e-6 < wall_n
    ):
        raise ValueError("Invalid or contradictory session telemetry metrics")

    bend_r = value["bend_r_mm"]
    tightest_bend = value["tightest_bend_mm"]
    if bend_r is not None and _finite_number(bend_r, "bend_r_mm") <= 0:
        raise ValueError("bend_r_mm must be positive")
    if tightest_bend is not None:
        tb_val = _finite_number(tightest_bend, "tightest_bend_mm")
        if tb_val <= 0:
            raise ValueError("tightest_bend_mm must be positive")
        if bend_r is not None and tb_val > float(bend_r) + 1e-2:
            raise ValueError("tightest_bend_mm cannot exceed current bend_r_mm")
    elif bend_r is not None:
        raise ValueError("tightest_bend_mm missing while bend_r_mm is present")

    hub_deg = _finite_number(value["hub_deg"], "hub_deg")
    tip_deg = _finite_number(value["tip_deg"], "tip_deg")
    torque_lag = _finite_number(value["torque_lag_deg"], "torque_lag_deg")
    max_lag = _finite_number(value["max_torque_lag_deg"], "max_torque_lag_deg")
    if (
        torque_lag < 0
        or abs(torque_lag - round(abs(hub_deg - tip_deg), 1)) > 0.15
        or max_lag + 1e-6 < torque_lag
    ):
        raise ValueError("Invalid session twist or torque lag telemetry")

    nodes = value["nodes_ras"]
    if not isinstance(nodes, list) or len(nodes) != wire_nodes:
        raise ValueError("Session nodes_ras length disagrees with wire_nodes")
    parsed_nodes = [_point3(pt, "wire node") for pt in nodes]
    tip_pt = _point3(value["tip_ras"], "tip_ras")
    if math.dist(tip_pt, parsed_nodes[-1]) > 1e-3:
        raise ValueError("Session tip_ras does not match final wire node")

    _validate_view(value["view"])
    _validate_fluoro_png(value["fluoro_png_base64"], required=not diverged)

    msg = value["last_message"]
    if not isinstance(msg, str) or len(msg) > 256:
        raise ValueError("Invalid last_message")
    return value
