"""Pure version, coordinate-frame, and schema contract for Lumen Phase 1.

Stdlib-only (plus pure-stdlib ``planner.carm_geometry``) so both the lightweight
API server and the isolated ``.runtime/lumen-runtime`` worker share one contract
without importing NumPy, NiBabel, or Lumen in the API process.
"""

import hashlib
import itertools
import json
import math

from planner.carm_geometry import angle_label

LUMEN_ALGORITHM_VERSION = "lumen-access-routes-v1"
LUMEN_METHOD = "lumen_vascular_tree_route_ranker_v1"
LUMEN_SOURCE_COMMIT = "199ed5a7feb9a3ac77fd889f892e0815bbb1e6d5"

MAX_CANDIDATE_ROUTES = 5
MAX_ROUTE_POINTS = 128
MAX_TREE_EDGES = 256
MAX_TREE_EDGE_POINTS = 24
MAX_LUMEN_INPUT_BYTES = 16384
MAX_LUMEN_OUTPUT_BYTES = 524288
MIN_GUIDE_RADIUS_MM = 0.5
MAX_GUIDE_RADIUS_MM = 15.0
MAX_COORD_MM = 1e6

_SCORE_COMPONENT_KEYS = frozenset(
    ("length_term", "caliber_term", "tortuosity_term", "bend_term", "junction_term")
)


def encoded(value):
    """Canonical compact JSON with NaN/Infinity rejected."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _finite_number(value, label):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Invalid {label}")
    return float(value)


def _point3(value, label="point"):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"Invalid {label}")
    coords = tuple(_finite_number(coord, label) for coord in value)
    if any(abs(coord) > MAX_COORD_MM for coord in coords):
        raise ValueError(f"Out-of-range {label}")
    return coords


def ras_to_lps(point):
    """Convert a patient RAS millimeter point (x=R, y=A, z=S) to DICOM LPS (-x, -y, z)."""
    x, y, z = _point3(point, "RAS point")
    return (-x + 0.0, -y + 0.0, z + 0.0)


def lps_to_ras(point):
    """Convert a DICOM LPS millimeter point (x=L, y=P, z=S) to patient RAS (-x, -y, z)."""
    x, y, z = _point3(point, "LPS point")
    return (-x + 0.0, -y + 0.0, z + 0.0)


def _det3(matrix):
    m = matrix
    return (
        m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1])
        - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
        + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0])
    )


def affine_ras_to_lps(affine):
    """Convert a 4x4 voxel-to-RAS millimeter affine to voxel-to-LPS millimeter.

    Applies ``diag(-1, -1, 1, 1) @ affine`` (a proper 180-degree rotation about
    the superior axis with determinant +1, preserving surface handedness).
    """
    if not isinstance(affine, (list, tuple)) or len(affine) != 4:
        raise ValueError("Invalid affine matrix")
    rows = []
    for row in affine:
        if not isinstance(row, (list, tuple)) or len(row) != 4:
            raise ValueError("Invalid affine row")
        rows.append([_finite_number(v, "affine entry") for v in row])
    if rows[3] != [0.0, 0.0, 0.0, 1.0]:
        raise ValueError("Affine bottom row must be [0, 0, 0, 1]")
    det = _det3(rows)
    if not math.isfinite(det) or abs(det) < 1e-12:
        raise ValueError("Singular affine matrix")
    return [
        [-v + 0.0 for v in rows[0]],
        [-v + 0.0 for v in rows[1]],
        [v + 0.0 for v in rows[2]],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _validate_polyline(points, *, min_points, max_points, label):
    if not isinstance(points, list) or not min_points <= len(points) <= max_points:
        raise ValueError(f"Invalid {label} point count")
    parsed = [_point3(p, label) for p in points]
    for prev, curr in itertools.pairwise(parsed):
        if math.dist(prev, curr) <= 1e-9:
            raise ValueError(f"Duplicate adjacent point in {label}")
    return parsed


def _validate_wall_error(wall_error):
    if not isinstance(wall_error, dict) or set(wall_error) != {"median_mm", "p95_mm", "max_mm"}:
        raise ValueError("Invalid wall_error_mm summary")
    med = _finite_number(wall_error["median_mm"], "wall median")
    p95 = _finite_number(wall_error["p95_mm"], "wall p95")
    mx = _finite_number(wall_error["max_mm"], "wall max")
    if med < 0 or p95 < med - 1e-9 or mx < p95 - 1e-9:
        raise ValueError("Contradictory wall_error_mm quantiles")


def _validate_tree_summary(summary):
    expected = {"node_count", "edge_count", "total_length_mm", "cache_hit", "edges"}
    if not isinstance(summary, dict) or set(summary) != expected:
        raise ValueError("Invalid tree_summary")
    node_count = summary["node_count"]
    edge_count = summary["edge_count"]
    if (
        type(node_count) is not int
        or node_count < 2
        or type(edge_count) is not int
        or not 1 <= edge_count <= MAX_TREE_EDGES
        or type(summary["cache_hit"]) is not bool
    ):
        raise ValueError("Invalid tree_summary counts")
    total_len = _finite_number(summary["total_length_mm"], "tree total length")
    if total_len <= 0:
        raise ValueError("Tree total length must be positive")
    edges = summary["edges"]
    if not isinstance(edges, list) or len(edges) != edge_count:
        raise ValueError("Tree edges list length disagrees with edge_count")
    seen_ids = set()
    for edge in edges:
        edge_keys = {
            "edge_id",
            "node_a",
            "node_b",
            "length_mm",
            "median_diameter_mm",
            "polyline_ras",
        }
        if not isinstance(edge, dict) or set(edge) != edge_keys:
            raise ValueError("Invalid tree edge entry")
        eid = edge["edge_id"]
        if (
            not isinstance(eid, str)
            or not 1 <= len(eid) <= 64
            or eid in seen_ids
            or not isinstance(edge["node_a"], str)
            or not edge["node_a"]
            or not isinstance(edge["node_b"], str)
            or not edge["node_b"]
        ):
            raise ValueError("Invalid tree edge identifiers")
        seen_ids.add(eid)
        if _finite_number(edge["length_mm"], "edge length") <= 0:
            raise ValueError("Edge length must be positive")
        if _finite_number(edge["median_diameter_mm"], "edge diameter") <= 0:
            raise ValueError("Edge diameter must be positive")
        _validate_polyline(
            edge["polyline_ras"],
            min_points=2,
            max_points=MAX_TREE_EDGE_POINTS,
            label="tree edge polyline",
        )
    return seen_ids


def _validate_guide_parking(parking, route_length_mm, expected_guide_radius_mm):
    expected = {
        "mode",
        "guide_radius_mm",
        "park_ras",
        "distance_from_entry_mm",
        "distal_micro_travel_mm",
    }
    if not isinstance(parking, dict) or set(parking) != expected:
        raise ValueError("Invalid guide_parking section")
    mode = parking["mode"]
    expected_mode = "auto" if expected_guide_radius_mm is None else "explicit_mm"
    if mode != expected_mode:
        raise ValueError("guide_parking mode does not match request parameters")
    radius = parking["guide_radius_mm"]
    if radius is not None:
        r_val = _finite_number(radius, "guide_radius_mm")
        if not MIN_GUIDE_RADIUS_MM <= r_val <= MAX_GUIDE_RADIUS_MM:
            raise ValueError("Out-of-range guide_radius_mm")
        if expected_guide_radius_mm is not None and not math.isclose(
            r_val, float(expected_guide_radius_mm), rel_tol=0.0, abs_tol=1e-6
        ):
            raise ValueError("guide_radius_mm does not match requested radius")
    elif mode == "explicit_mm":
        raise ValueError("explicit_mm guide parking requires guide_radius_mm")
    _point3(parking["park_ras"], "guide park point")
    dist_entry = _finite_number(parking["distance_from_entry_mm"], "guide park distance")
    distal = _finite_number(parking["distal_micro_travel_mm"], "distal micro travel")
    if dist_entry < 0 or distal < 0:
        raise ValueError("Guide parking distances must be non-negative")
    if abs((dist_entry + distal) - route_length_mm) > max(0.5, 0.02 * route_length_mm):
        raise ValueError("Guide parking distances do not sum to route length")


def _validate_working_view(view):
    expected = {
        "focus_kind",
        "isocenter_ras",
        "primary_deg",
        "secondary_deg",
        "foreshortening_percent",
        "angle_label",
    }
    if not isinstance(view, dict) or set(view) != expected:
        raise ValueError("Invalid working_view proposal")
    if view["focus_kind"] not in ("worst_junction", "tightest_bend", "target_segment"):
        raise ValueError("Invalid working_view focus_kind")
    _point3(view["isocenter_ras"], "working_view isocenter")
    primary = _finite_number(view["primary_deg"], "primary_deg")
    secondary = _finite_number(view["secondary_deg"], "secondary_deg")
    foreshortening = _finite_number(view["foreshortening_percent"], "foreshortening_percent")
    if not -120.0 <= primary <= 120.0 or not -45.0 <= secondary <= 45.0:
        raise ValueError("Working view angles exceed proposal limits")
    if not 0.0 <= foreshortening <= 100.0:
        raise ValueError("Invalid foreshortening_percent")
    if view["angle_label"] != angle_label(primary, secondary):
        raise ValueError("Working view angle_label does not match angles")


def _validate_route(
    route,
    expected_rank,
    *,
    tree_edge_ids,
    snapped_target_ras,
    expected_entry_source,
    expected_guide_radius_mm,
):
    expected = {
        "rank",
        "entry_node_id",
        "entry_ras",
        "entry_source",
        "edge_ids",
        "polyline_ras",
        "length_mm",
        "chord_mm",
        "tortuosity_index",
        "min_lumen_diameter_mm",
        "median_lumen_diameter_mm",
        "narrowest_point_ras",
        "tightest_bend_radius_mm",
        "tightest_bend_point_ras",
        "junction_count",
        "worst_junction_angle_deg",
        "worst_junction_ras",
        "guide_parking",
        "working_view",
        "score",
        "score_components",
    }
    if not isinstance(route, dict) or set(route) != expected:
        raise ValueError("Invalid access route entry")
    if type(route["rank"]) is not int or route["rank"] != expected_rank:
        raise ValueError("Invalid route rank sequence")
    if not isinstance(route["entry_node_id"], str) or not route["entry_node_id"]:
        raise ValueError("Invalid entry_node_id")
    entry_pt = _point3(route["entry_ras"], "entry_ras")
    if route["entry_source"] != expected_entry_source:
        raise ValueError("Invalid entry_source")
    edge_ids = route["edge_ids"]
    if (
        not isinstance(edge_ids, list)
        or not 1 <= len(edge_ids) <= MAX_TREE_EDGES
        or any(not isinstance(eid, str) or eid not in tree_edge_ids for eid in edge_ids)
    ):
        raise ValueError("Invalid route edge_ids")
    poly = _validate_polyline(
        route["polyline_ras"],
        min_points=2,
        max_points=MAX_ROUTE_POINTS,
        label="route polyline",
    )
    if math.dist(poly[0], entry_pt) > 1e-2 or math.dist(poly[-1], snapped_target_ras) > 1e-2:
        raise ValueError("Route polyline endpoints do not match entry and snapped target")
    length = _finite_number(route["length_mm"], "route length_mm")
    chord = _finite_number(route["chord_mm"], "route chord_mm")
    tortuosity = _finite_number(route["tortuosity_index"], "tortuosity_index")
    if length <= 0 or chord <= 0 or tortuosity < 1.0 - 1e-6:
        raise ValueError("Invalid route length or tortuosity")
    min_diam = _finite_number(route["min_lumen_diameter_mm"], "min_lumen_diameter_mm")
    med_diam = _finite_number(route["median_lumen_diameter_mm"], "median_lumen_diameter_mm")
    if min_diam <= 0 or med_diam < min_diam - 1e-9:
        raise ValueError("Invalid route lumen diameters")
    _point3(route["narrowest_point_ras"], "narrowest_point_ras")

    bend_r = route["tightest_bend_radius_mm"]
    bend_pt = route["tightest_bend_point_ras"]
    if (bend_r is None) != (bend_pt is None):
        raise ValueError("tightest_bend_radius_mm and tightest_bend_point_ras must be paired")
    if bend_r is not None:
        if _finite_number(bend_r, "tightest_bend_radius_mm") <= 0:
            raise ValueError("tightest_bend_radius_mm must be positive")
        _point3(bend_pt, "tightest_bend_point_ras")

    j_count = route["junction_count"]
    j_angle = route["worst_junction_angle_deg"]
    j_pt = route["worst_junction_ras"]
    if type(j_count) is not int or j_count < 0:
        raise ValueError("Invalid junction_count")
    if j_count == 0:
        if j_angle is not None or j_pt is not None:
            raise ValueError("Route with zero junctions cannot report a worst junction")
    else:
        if j_angle is None or j_pt is None:
            raise ValueError("Route with junctions must report worst junction angle and point")
        deg = _finite_number(j_angle, "worst_junction_angle_deg")
        if not 0.0 <= deg <= 180.0:
            raise ValueError("Out-of-range worst_junction_angle_deg")
        _point3(j_pt, "worst_junction_ras")

    _validate_guide_parking(route["guide_parking"], length, expected_guide_radius_mm)
    _validate_working_view(route["working_view"])

    score = _finite_number(route["score"], "route score")
    comps = route["score_components"]
    if not isinstance(comps, dict) or set(comps) != _SCORE_COMPONENT_KEYS:
        raise ValueError("Invalid score_components")
    comp_sum = 0.0
    for key in _SCORE_COMPONENT_KEYS:
        val = _finite_number(comps[key], f"score_components.{key}")
        if val < 0:
            raise ValueError("Negative score component")
        comp_sum += val
    if score < 0 or abs(score - comp_sum) > 1e-5:
        raise ValueError("Route score does not match sum of score_components")
    return score


def validate_access_routes_result(value, job):
    """Strictly verify a Lumen access-routes worker payload against its job."""
    job_sha256 = hashlib.sha256(encoded(job).encode()).hexdigest()
    if not isinstance(value, dict) or value.get("job_sha256") != job_sha256:
        raise ValueError("Lumen result does not match the submitted job")
    if len(encoded(value).encode()) > MAX_LUMEN_OUTPUT_BYTES:
        raise ValueError("Lumen output exceeds its size bound")

    expected = {
        "job_sha256",
        "method",
        "lumen_commit",
        "clinical_validation",
        "device_calibrated",
        "operator_confirmation_required",
        "spatial_units",
        "coordinate_system",
        "grid_shape",
        "target_ras",
        "snapped_target_ras",
        "target_snap_distance_mm",
        "wall_error_mm",
        "tree_summary",
        "routes",
    }
    if set(value) != expected:
        raise ValueError("Invalid Lumen access-routes result fields")
    if (
        value["method"] != LUMEN_METHOD
        or value["lumen_commit"] != LUMEN_SOURCE_COMMIT
        or value["clinical_validation"] is not False
        or value["device_calibrated"] is not False
        or value["operator_confirmation_required"] is not True
        or value["spatial_units"] != "mm"
        or value["coordinate_system"] != "RAS"
    ):
        raise ValueError("Invalid Lumen provenance or validation flags")

    shape = value["grid_shape"]
    if (
        not isinstance(shape, list)
        or len(shape) != 3
        or any(type(n) is not int or not 1 <= n <= 2048 for n in shape)
    ):
        raise ValueError("Invalid grid_shape")

    target_pt = _point3(value["target_ras"], "target_ras")
    req_target = _point3(job["parameters"]["target_ras"], "requested target_ras")
    if math.dist(target_pt, req_target) > 1e-3:
        raise ValueError("Result target_ras does not match requested target_ras")
    snapped_target = _point3(value["snapped_target_ras"], "snapped_target_ras")
    snap_distance = _finite_number(value["target_snap_distance_mm"], "target_snap_distance_mm")
    if snap_distance < 0:
        raise ValueError("Negative target_snap_distance_mm")
    if abs(snap_distance - math.dist(target_pt, snapped_target)) > 1e-3:
        raise ValueError("target_snap_distance_mm does not match target and snapped target")
    _validate_wall_error(value["wall_error_mm"])
    tree_edge_ids = _validate_tree_summary(value["tree_summary"])

    params = job["parameters"]
    max_routes = params["max_routes"]
    expected_entry_source = "operator" if params.get("entry_ras") is not None else "auto_caudal"
    expected_guide_radius_mm = params.get("guide_radius_mm")
    routes = value["routes"]
    if not isinstance(routes, list) or not 1 <= len(routes) <= max_routes:
        raise ValueError("Invalid candidate route count")
    prev_score = -1.0
    for idx, route in enumerate(routes, start=1):
        score = _validate_route(
            route,
            idx,
            tree_edge_ids=tree_edge_ids,
            snapped_target_ras=snapped_target,
            expected_entry_source=expected_entry_source,
            expected_guide_radius_mm=expected_guide_radius_mm,
        )
        if score + 1e-9 < prev_score:
            raise ValueError("Routes are not sorted by non-decreasing geometric score")
        prev_score = score
    return value
