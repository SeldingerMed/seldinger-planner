"""Lumen Phase 2 automated pre-op navigation replay (Newton/Warp CPU solver).

Runs exclusively inside the isolated ``.runtime/lumen-solver-runtime``
environment (where NumPy, SciPy, NiBabel, scikit-image, ``warp-lang``,
``newton``, and ``seldinger-lumen`` are installed). Reuses Phase 1's cached
``VascularTree`` asset under ``<blob_dir>/lumen-cache/<mask_sha256>.json.gz``,
splits the target (and optional operator entry) directly on the full branching
asset so side branches remain intact, runs ``TreeNavEnv`` with
``FollowPolicy`` on CPU, extracts wall-force/bend/stall hotspots, and converts
all coordinates back to patient RAS millimeters.

All outputs are non-clinical, uncalibrated simulation diagnostics.
"""

from __future__ import annotations

import itertools
import math
from pathlib import Path

import numpy as np

from planner.lumen_contract import (
    LUMEN_SOURCE_COMMIT,
    MAX_GUIDE_RADIUS_MM,
    MAX_ROUTE_POINTS,
    MIN_GUIDE_RADIUS_MM,
    _point3,
    lps_to_ras,
    ras_to_lps,
)
from planner.lumen_replay_contract import (
    DEFAULT_REPLAY_STEPS,
    LUMEN_REPLAY_METHOD,
    MAX_REPLAY_STEPS,
    MAX_STALL_HOTSPOTS,
    MAX_STORED_FRAMES,
    MIN_REPLAY_STEPS,
    NEWTON_SOURCE_COMMIT,
    PHYSICS_DISCLOSURE,
    WIRE_PRESETS,
)
from planner.lumen_routes import (
    MAX_ENTRY_SNAP_MM,
    MAX_TARGET_SNAP_MM,
    MIN_ROUTE_LENGTH_MM,
    _candidate_entries,
    _interp_frame,
    _subsample_polyline,
    extract_vascular_asset,
)

_ENDPOINT_SNAP_MM = 0.75
_STALL_DEDUP_RADIUS_MM = 3.0
_STALL_DEDUP_STEPS = 15


def _unit_vec(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    return vec / norm if norm > 1e-12 else vec


def _frame_basis_at_s(frame, s: float) -> tuple[np.ndarray, np.ndarray]:
    """Interpolate (m1, m2) orthonormal cross-section axes on ``frame`` at ``s``."""
    s_clamped = float(np.clip(s, 0.0, frame.length))
    idx = int(np.searchsorted(frame.cum_s, s_clamped, side="right")) - 1
    idx = int(np.clip(idx, 0, len(frame.points) - 2))
    seg_len = float(frame.cum_s[idx + 1] - frame.cum_s[idx])
    u = (
        0.0
        if seg_len <= 1e-12
        else float(np.clip((s_clamped - frame.cum_s[idx]) / seg_len, 0.0, 1.0))
    )
    tangent = _unit_vec(frame.tangents[idx] + u * (frame.tangents[idx + 1] - frame.tangents[idx]))
    m1_raw = frame.m1[idx] + u * (frame.m1[idx + 1] - frame.m1[idx])
    m1 = _unit_vec(m1_raw - float(np.dot(m1_raw, tangent)) * tangent)
    if float(np.linalg.norm(m1)) <= 1e-9:
        m1 = _unit_vec(frame.m1[idx] - float(np.dot(frame.m1[idx], tangent)) * tangent)
    m2 = _unit_vec(np.cross(tangent, m1))
    return m1, m2


def _resample_lumen_field_for_subedge(
    orig_frame, orig_lf, sub_frame, s_offset: float
) -> np.ndarray:
    """Resample ``orig_lf`` onto ``sub_frame`` compensating for RMF twist at split start."""
    s_orig = np.clip(s_offset + sub_frame.cum_s, 0.0, orig_frame.length)
    theta_grid = np.asarray(orig_lf.theta, dtype=float)
    if len(theta_grid) == 1:
        return orig_lf.eval_grid(s_orig, theta_grid)

    cos_t = np.cos(theta_grid)
    sin_t = np.sin(theta_grid)
    out = np.empty((len(s_orig), len(theta_grid)), dtype=float)
    for i, s_val in enumerate(s_orig):
        m1_orig, m2_orig = _frame_basis_at_s(orig_frame, float(s_val))
        m1_sub = sub_frame.m1[i]
        m2_sub = sub_frame.m2[i]
        # Compute circumferential twist angle from sub_frame.m1 to orig_frame.m1.
        dirs = cos_t[:, None] * m1_sub[None, :] + sin_t[:, None] * m2_sub[None, :]
        proj1 = dirs @ m1_orig
        proj2 = dirs @ m2_orig
        theta_orig = np.arctan2(proj2, proj1)
        for j, th in enumerate(theta_orig):
            out[i, j] = orig_lf.eval(float(s_val), float(th))
    return out


def _dedup_points(points: np.ndarray, tol: float = 1e-5) -> np.ndarray:
    keep = [points[0]]
    for pt in points[1:]:
        if float(np.linalg.norm(pt - keep[-1])) > tol:
            keep.append(pt)
    if len(keep) == 1:
        keep.append(points[-1])
    return np.asarray(keep, dtype=float)


def _unique_node_name(existing: set[str], base: str) -> str:
    candidate = base
    suffix = 1
    while candidate in existing:
        candidate = f"{base}_{suffix}"
        suffix += 1
    existing.add(candidate)
    return candidate


def _split_asset_at_sites(asset, site_specs: list[tuple[str, int, float]]):
    """Clone ``asset`` and split edges at requested ``(site_base_name, edge_index, s_mm)``.

    Preserves all unrelated edges and side branches, snaps sites within
    ``_ENDPOINT_SNAP_MM`` of an edge endpoint directly to that node, and
    re-aligns non-axisymmetric ``LumenField`` theta coordinates to each split
    sub-edge's new rotation-minimizing frame.

    Returns ``(new_asset, resolved_node_ids)`` mapping ``site_base_name`` to
    its node ID in ``new_asset``.
    """
    from lumen.assets.schema import Asset, DeviceSpawn, Edge, Frame, Node
    from lumen.core.frame import CenterlineFrame

    node_positions: dict[str, np.ndarray] = {
        n.id: np.asarray(n.position_mm, dtype=float).copy() for n in asset.nodes
    }
    used_node_names = set(node_positions)
    used_edge_ids = {e.id for e in asset.edges}

    edge_splits: dict[int, list[tuple[float, str, str]]] = {}
    resolved: dict[str, str] = {}

    edge_frames = []
    for edge in asset.edges:
        pts, _lf = asset.edge_arrays(edge)
        edge_frames.append(CenterlineFrame(pts))

    for site_key, ei, raw_s in site_specs:
        edge = asset.edges[ei]
        frame = edge_frames[ei]
        s_val = float(np.clip(raw_s, 0.0, frame.length))
        if s_val <= _ENDPOINT_SNAP_MM:
            resolved[site_key] = edge.node_a
        elif frame.length - s_val <= _ENDPOINT_SNAP_MM:
            resolved[site_key] = edge.node_b
        else:
            edge_splits.setdefault(ei, []).append((s_val, site_key, f"__site_{site_key}"))

    new_edges: list[Edge] = []
    for ei, edge in enumerate(asset.edges):
        splits = edge_splits.get(ei)
        if not splits:
            new_edges.append(
                Edge(
                    id=edge.id,
                    node_a=edge.node_a,
                    node_b=edge.node_b,
                    centerline_mm=[list(map(float, p)) for p in edge.centerline_mm],
                    s_grid=list(map(float, edge.s_grid)),
                    theta_grid=list(map(float, edge.theta_grid)),
                    R=[list(map(float, row)) for row in edge.R],
                )
            )
            continue

        splits.sort(key=lambda item: item[0])
        pts, orig_lf = asset.edge_arrays(edge)
        orig_frame = edge_frames[ei]

        # Collapse splits that land within _ENDPOINT_SNAP_MM of a previous split on the same edge.
        merged_splits: list[tuple[float, str]] = []
        for s_val, site_key, base_name in splits:
            if merged_splits and abs(s_val - merged_splits[-1][0]) <= _ENDPOINT_SNAP_MM:
                resolved[site_key] = merged_splits[-1][1]
                continue
            nid = _unique_node_name(used_node_names, base_name)
            pos = _interp_frame(orig_frame, np.array([s_val]))[0]
            node_positions[nid] = pos
            resolved[site_key] = nid
            merged_splits.append((s_val, nid))

        stations: list[tuple[float, str]] = (
            [(0.0, edge.node_a)] + merged_splits + [(orig_frame.length, edge.node_b)]
        )
        for seg_idx, ((s_lo, na), (s_hi, nb)) in enumerate(itertools.pairwise(stations)):
            p_start = node_positions[na]
            p_end = node_positions[nb]
            mask = (orig_frame.cum_s > s_lo + 1e-4) & (orig_frame.cum_s < s_hi - 1e-4)
            interior = pts[mask]
            raw_poly = (
                np.vstack([p_start, interior, p_end])
                if len(interior) > 0
                else np.vstack([p_start, p_end])
            )
            sub_poly = _dedup_points(raw_poly)
            sub_poly[0] = p_start
            sub_poly[-1] = p_end
            sub_frame = CenterlineFrame(sub_poly)
            r_sub = _resample_lumen_field_for_subedge(orig_frame, orig_lf, sub_frame, s_lo)
            sub_edge_id = (
                edge.id
                if seg_idx == 0
                else _unique_node_name(used_edge_ids, f"{edge.id}_s{seg_idx}")
            )
            new_edges.append(
                Edge(
                    id=sub_edge_id,
                    node_a=na,
                    node_b=nb,
                    centerline_mm=sub_poly.tolist(),
                    s_grid=sub_frame.cum_s.tolist(),
                    theta_grid=orig_lf.theta.tolist(),
                    R=r_sub.tolist(),
                )
            )

    new_asset = Asset(
        frame=Frame(
            name=asset.frame.name,
            spacing_mm=tuple(asset.frame.spacing_mm),
            origin_mm=tuple(asset.frame.origin_mm),
        ),
        nodes=[
            Node(id=nid, position_mm=tuple(map(float, pos))) for nid, pos in node_positions.items()
        ],
        edges=new_edges,
        device_spawn=DeviceSpawn(node_id=asset.device_spawn.node_id),
        provenance=asset.provenance,
        version=asset.version,
    )
    return new_asset, resolved


def _resolve_auto_guide_radius_mm(
    tree,
    route: list[int],
    start_node: str,
    target_node: str,
    actual_start_node: str,
) -> float | None:
    """Identify which ``GUIDE_AUTO_MM`` size produced ``TreeNavEnv``'s parked start node."""
    from lumen.core.frame import CenterlineFrame
    from lumen.envs.tree_nav import (
        GUIDE_AUTO_MM,
        MIN_WIRE_NODES,
        _route_polyline,
        _wire_fit,
        auto_guide_start,
        guide_start,
    )

    upstream_start = auto_guide_start(tree, route, start_node)
    if upstream_start != actual_start_node:
        raise RuntimeError("Auto guide start node disagreed with TreeNavEnv start_node")
    if actual_start_node == start_node:
        return None
    for radius in GUIDE_AUTO_MM:
        upto = len(route)
        while upto and float(np.mean(tree.edges[route[upto - 1]].lf.R)) >= radius:
            upto -= 1
        if not upto:
            continue
        parked = guide_start(tree, route[:upto], start_node, radius)
        if parked is None:
            continue
        rest = tree.route(target_node, parked)
        if not rest:
            continue
        if _wire_fit(CenterlineFrame(_route_polyline(tree, rest, parked)).length) >= MIN_WIRE_NODES:
            if parked == actual_start_node:
                return float(radius)
            break
    raise RuntimeError("Could not reconcile TreeNavEnv auto guide start with GUIDE_AUTO_MM")


def _tightest_bend_vertex(nodes_lps: np.ndarray) -> tuple[float | None, np.ndarray | None]:
    """Return ``(radius_mm, vertex_lps)`` at the sharpest wire joint, matching Lumen's formula."""
    pts = np.asarray(nodes_lps, dtype=float)
    seg = np.diff(pts, axis=0)
    lengths = np.linalg.norm(seg, axis=1)
    if len(seg) < 2 or not (lengths > 1e-9).all():
        return None, None
    tangents = seg / lengths[:, None]
    angles = np.arccos(np.clip(np.sum(tangents[1:] * tangents[:-1], axis=1), -1.0, 1.0))
    bent = np.where(angles > 1e-3)[0]
    if len(bent) == 0:
        return None, None
    radii = 0.5 * (lengths[bent + 1] + lengths[bent]) / angles[bent]
    min_pos = int(np.argmin(radii))
    vertex_idx = int(bent[min_pos]) + 1
    return round(float(radii[min_pos]), 2), pts[vertex_idx]


def _peak_contact_point_lps(tree, nodes_lps: np.ndarray, device_radius_mm: float) -> np.ndarray:
    """Locate the wire node pressing closest to or into the vessel wall."""
    best_idx = len(nodes_lps) - 1
    best_pen = -math.inf
    for idx, pt in enumerate(nodes_lps):
        pr = tree.project(pt)
        pen = float(pr.r + device_radius_mm - pr.R)
        if math.isfinite(pen) and pen > best_pen:
            best_pen = pen
            best_idx = idx
    return np.asarray(nodes_lps[best_idx], dtype=float)


def _detect_stalls(frames_out: list[dict]) -> list[dict]:
    """Extract deduplicated off-route and pullback-probe stall hotspots."""
    raw_stalls: list[dict] = []
    for idx in range(1, len(frames_out)):
        prev = frames_out[idx - 1]
        curr = frames_out[idx]
        reason: str | None = None
        if curr["off_route"] and not prev["off_route"]:
            reason = "off_route"
        elif (
            curr["action"][0] < -0.5
            and prev["action"][0] >= -0.5
            and not (raw_stalls and curr["step"] - raw_stalls[-1]["step"] <= 2)
        ):
            # Skip duplicate pullback trigger right after an off-route onset.
            reason = "pullback_probe"
        if reason is None:
            continue
        tip_ras = curr["tip_ras"]
        if raw_stalls:
            last = raw_stalls[-1]
            if (
                curr["step"] - last["step"] <= _STALL_DEDUP_STEPS
                and math.dist(tip_ras, last["point_ras"]) <= _STALL_DEDUP_RADIUS_MM
            ):
                continue
        raw_stalls.append(
            {
                "step": curr["step"],
                "point_ras": list(tip_ras),
                "reason": reason,
                "left_mm": curr["left_mm"],
            }
        )
    return raw_stalls


def _subsample_frames(frames: list[dict], *, pinned_indices: set[int]) -> list[dict]:
    """Subsample frames to ``MAX_STORED_FRAMES`` while retaining every pinned anchor."""
    n = len(frames)
    if n <= MAX_STORED_FRAMES:
        return frames
    selected = {idx for idx in pinned_indices if 0 <= idx < n}
    selected.add(0)
    selected.add(n - 1)
    if len(selected) >= MAX_STORED_FRAMES:
        chosen = sorted(selected)[:MAX_STORED_FRAMES]
        if chosen[-1] != n - 1:
            chosen[-1] = n - 1
        return [frames[i] for i in chosen]

    remaining = MAX_STORED_FRAMES - len(selected)
    # Draw evenly spaced candidates across the full rollout and fill free slots.
    grid = np.linspace(0, n - 1, MAX_STORED_FRAMES)
    for raw_idx in grid:
        if remaining <= 0:
            break
        idx = round(float(raw_idx))
        if idx not in selected:
            selected.add(idx)
            remaining -= 1
    if remaining > 0:
        for idx in range(n):
            if remaining <= 0:
                break
            if idx not in selected:
                selected.add(idx)
                remaining -= 1
    return [frames[i] for i in sorted(selected)]


def run_nav_replay(
    vessel_mask: np.ndarray,
    affine_ras: np.ndarray,
    *,
    target_ras,
    entry_ras=None,
    wire: str = "auto",
    guide_radius_mm: float | None = None,
    max_steps: int = DEFAULT_REPLAY_STEPS,
    spatial_units: str = "mm",
    mask_sha256: str | None = None,
    cache_path: Path | None = None,
    voxel_mm: float | None = None,
    error_samples: int = 40_000,
) -> dict:
    """Run Lumen's ``TreeNavEnv`` + ``FollowPolicy`` rollout in patient RAS mm."""
    import warp as wp
    from lumen.core.tree import VascularTree
    from lumen.envs.tree_nav import MIN_WIRE_NODES, TreeNavEnv, _wire_fit
    from lumen.viewer.record import FollowPolicy, record

    wp.config.log_level = getattr(wp, "LOG_WARNING", 30)

    if wire not in WIRE_PRESETS:
        raise ValueError(f"wire must be one of {WIRE_PRESETS}")
    if type(max_steps) is not int or not MIN_REPLAY_STEPS <= max_steps <= MAX_REPLAY_STEPS:
        raise ValueError(
            f"max_steps must be an integer between {MIN_REPLAY_STEPS} and {MAX_REPLAY_STEPS}"
        )
    if guide_radius_mm is not None:
        if (
            isinstance(guide_radius_mm, bool)
            or not isinstance(guide_radius_mm, (int, float))
            or not math.isfinite(guide_radius_mm)
            or not MIN_GUIDE_RADIUS_MM <= float(guide_radius_mm) <= MAX_GUIDE_RADIUS_MM
        ):
            raise ValueError("guide_radius_mm is out of range")
        guide_radius_mm = float(guide_radius_mm)

    validated_target = _point3(target_ras, "target_ras")
    validated_entry = _point3(entry_ras, "entry_ras") if entry_ras is not None else None
    target_ras_pt = [round(v, 4) for v in validated_target]
    target_lps = np.asarray(ras_to_lps(validated_target), dtype=float)
    entry_lps = (
        np.asarray(ras_to_lps(validated_entry), dtype=float)
        if validated_entry is not None
        else None
    )

    asset, wall_error_mm, cache_hit = extract_vascular_asset(
        vessel_mask,
        affine_ras,
        spatial_units=spatial_units,
        mask_sha256=mask_sha256,
        cache_path=cache_path,
        voxel_mm=voxel_mm,
        error_samples=error_samples,
    )
    base_tree = VascularTree(asset)
    target_proj = base_tree.project(target_lps)
    t_ei = target_proj.edge_index
    t_edge = base_tree.edges[t_ei]
    t_s = float(np.clip(target_proj.s, 0.0, t_edge.frame.length))
    snapped_target_raw = _interp_frame(t_edge.frame, np.array([t_s]))[0]
    if float(np.linalg.norm(target_lps - snapped_target_raw)) > MAX_TARGET_SNAP_MM:
        raise ValueError("Target point is too far from the extracted vascular tree")

    site_specs: list[tuple[str, int, float]] = [("target", t_ei, t_s)]
    if entry_lps is not None:
        entry_proj = base_tree.project(entry_lps)
        e_ei = entry_proj.edge_index
        e_edge = base_tree.edges[e_ei]
        e_s = float(np.clip(entry_proj.s, 0.0, e_edge.frame.length))
        snapped_entry_raw = _interp_frame(e_edge.frame, np.array([e_s]))[0]
        if float(np.linalg.norm(entry_lps - snapped_entry_raw)) > MAX_ENTRY_SNAP_MM:
            raise ValueError("Entry point is too far from the extracted vascular tree")
        if float(np.linalg.norm(snapped_entry_raw - snapped_target_raw)) < MIN_ROUTE_LENGTH_MM:
            raise ValueError("Entry and target points snap to the same vessel location")
        site_specs.append(("entry", e_ei, e_s))

    split_asset, resolved_nodes = _split_asset_at_sites(asset, site_specs)
    target_node_id = resolved_nodes["target"]
    split_tree = VascularTree(split_asset)
    snapped_target_lps = split_tree._node_pos[target_node_id]
    snap_dist_mm = float(np.linalg.norm(target_lps - snapped_target_lps))
    if snap_dist_mm > MAX_TARGET_SNAP_MM:
        raise ValueError("Target point is too far from the extracted vascular tree")

    if entry_lps is not None:
        entry_source = "operator"
        start_node_id = resolved_nodes["entry"]
        if start_node_id == target_node_id:
            raise ValueError("Entry and target points snap to the same vessel node")
        entry_snap_dist = float(np.linalg.norm(entry_lps - split_tree._node_pos[start_node_id]))
        if not math.isfinite(entry_snap_dist) or entry_snap_dist > MAX_ENTRY_SNAP_MM:
            raise ValueError("Entry point is too far from the extracted vascular tree")
        base_route = split_tree.route(target_node_id, start_node_id)
        base_len = split_tree.route_length(base_route)
        if _wire_fit(base_len) < MIN_WIRE_NODES:
            raise ValueError(
                f"Selected route ({base_len:.1f} mm) is too short for Lumen wire simulation"
            )
    else:
        entry_source = "auto_caudal"
        candidates = _candidate_entries(split_tree, split_asset, snapped_target_lps, max_routes=5)
        chosen_start: str | None = None
        chosen_route: list[int] | None = None
        for nid in candidates:
            if nid == target_node_id:
                continue
            try:
                route_edges = split_tree.route(target_node_id, nid)
            except ValueError:
                continue
            if _wire_fit(split_tree.route_length(route_edges)) >= MIN_WIRE_NODES:
                chosen_start = nid
                chosen_route = route_edges
                break
        if chosen_start is None or chosen_route is None:
            raise ValueError(
                "No connected caudal vascular route long enough for Lumen wire simulation"
            )
        start_node_id = chosen_start
        base_route = chosen_route

    entry_ras_pt = [round(v, 4) for v in lps_to_ras(split_tree._node_pos[start_node_id].tolist())]
    guide_mode = "auto" if guide_radius_mm is None else "explicit_mm"
    env_guide: float | str = "auto" if guide_radius_mm is None else guide_radius_mm

    env = TreeNavEnv(
        split_asset,
        target_node=target_node_id,
        start_node=start_node_id,
        wire=wire,
        guide_radius_mm=env_guide,
        max_steps=max_steps,
        device="cpu",
    )
    reported_guide_radius = (
        _resolve_auto_guide_radius_mm(
            split_tree, base_route, start_node_id, target_node_id, env.start_node
        )
        if guide_radius_mm is None
        else guide_radius_mm
    )
    replay = record(env, FollowPolicy(), steps=max_steps)

    raw_frames = replay["frames"]
    if not raw_frames:
        raise RuntimeError("Lumen replay produced no frames")

    frames_out: list[dict] = []
    raw_nodes_lps_list: list[np.ndarray] = []
    for raw in raw_frames:
        nodes_lps = np.asarray(raw["nodes"], dtype=float)
        raw_nodes_lps_list.append(nodes_lps)
        nodes_ras = [[round(v, 4) for v in lps_to_ras(pt.tolist())] for pt in nodes_lps]
        hub_deg = round(float(raw["wire"]["hub_deg"]), 1)
        tip_deg = round(float(raw["wire"]["tip_deg"]), 1)
        torque_lag = round(abs(hub_deg - tip_deg), 1)
        bend_r = raw["wire"]["bend_r_mm"]
        frames_out.append(
            {
                "step": int(raw["step"]),
                "nodes_ras": nodes_ras,
                "tip_ras": list(nodes_ras[-1]),
                "action": [round(float(raw["action"][0]), 3), round(float(raw["action"][1]), 3)],
                "left_mm": round(max(0.0, float(raw["left_mm"])), 2),
                "overlap_mm": round(max(0.0, float(raw["overlap_mm"])), 3),
                "off_route": bool(raw["off_route"]),
                "wall_n": round(max(0.0, float(raw["wire"]["wall_n"])), 5),
                "bend_r_mm": round(float(bend_r), 2) if bend_r is not None else None,
                "hub_deg": hub_deg,
                "tip_deg": tip_deg,
                "torque_lag_deg": torque_lag,
            }
        )

    peak_wf_idx = max(range(len(frames_out)), key=lambda i: frames_out[i]["wall_n"])
    peak_wall_n = frames_out[peak_wf_idx]["wall_n"]
    peak_wf_hotspot: dict | None = None
    if peak_wall_n > 0.0:
        peak_lps = _peak_contact_point_lps(
            env.tree, raw_nodes_lps_list[peak_wf_idx], float(env.device_radius_mm)
        )
        peak_wf_hotspot = {
            "step": frames_out[peak_wf_idx]["step"],
            "point_ras": [round(v, 4) for v in lps_to_ras(peak_lps.tolist())],
            "wall_n": peak_wall_n,
        }

    bent_indices = [i for i, f in enumerate(frames_out) if f["bend_r_mm"] is not None]
    tightest_bend_idx: int | None = None
    tightest_bend_mm: float | None = None
    tightest_bend_hotspot: dict | None = None
    if bent_indices:
        tightest_bend_idx = min(bent_indices, key=lambda i: frames_out[i]["bend_r_mm"])
        tightest_bend_mm = frames_out[tightest_bend_idx]["bend_r_mm"]
        _r_check, bend_lps = _tightest_bend_vertex(raw_nodes_lps_list[tightest_bend_idx])
        bend_ras = (
            [round(v, 4) for v in lps_to_ras(bend_lps.tolist())]
            if bend_lps is not None
            else list(frames_out[tightest_bend_idx]["tip_ras"])
        )
        tightest_bend_hotspot = {
            "step": frames_out[tightest_bend_idx]["step"],
            "point_ras": bend_ras,
            "bend_r_mm": tightest_bend_mm,
        }

    max_overlap_idx = max(range(len(frames_out)), key=lambda i: frames_out[i]["overlap_mm"])
    max_lag_idx = max(range(len(frames_out)), key=lambda i: frames_out[i]["torque_lag_deg"])

    all_stalls = _detect_stalls(frames_out)
    top_stalls = all_stalls[:MAX_STALL_HOTSPOTS]
    step_to_idx = {f["step"]: i for i, f in enumerate(frames_out)}

    pinned = {0, len(frames_out) - 1, max_overlap_idx, max_lag_idx}
    if peak_wall_n > 0.0:
        pinned.add(peak_wf_idx)
    if tightest_bend_idx is not None:
        pinned.add(tightest_bend_idx)
    for stall in top_stalls:
        pinned.add(step_to_idx[stall["step"]])

    stored_frames = _subsample_frames(frames_out, pinned_indices=pinned)

    raw_outcome = replay["outcome"]
    diverged = bool(raw_outcome.get("diverged", False))
    reached = bool(raw_outcome.get("reached", False)) and not diverged
    outcome = {
        "reached": reached,
        "diverged": diverged,
        "steps": int(raw_outcome["steps"]),
        "left_mm": frames_out[-1]["left_mm"],
        "max_overlap_mm": frames_out[max_overlap_idx]["overlap_mm"],
        "peak_wall_force_n": peak_wall_n,
        "tightest_bend_mm": tightest_bend_mm,
        "off_route_steps": sum(1 for f in frames_out if f["off_route"]),
        "stall_count": len(all_stalls),
        "max_torque_lag_deg": frames_out[max_lag_idx]["torque_lag_deg"],
    }

    route_pts_lps = np.asarray(env.route_frame.points, dtype=float)
    route_pts_ras = np.asarray([lps_to_ras(pt.tolist()) for pt in route_pts_lps], dtype=float)
    route_polyline_ras = _subsample_polyline(route_pts_ras, MAX_ROUTE_POINTS)
    wire_start_ras = list(route_polyline_ras[0])

    return {
        "method": LUMEN_REPLAY_METHOD,
        "lumen_commit": LUMEN_SOURCE_COMMIT,
        "newton_commit": NEWTON_SOURCE_COMMIT,
        "warp_version": str(wp.__version__),
        "clinical_validation": False,
        "device_calibrated": False,
        "operator_confirmation_required": True,
        "spatial_units": "mm",
        "coordinate_system": "RAS",
        "grid_shape": [int(n) for n in vessel_mask.shape],
        "tree_cache_hit": bool(cache_hit),
        "wall_error_mm": wall_error_mm,
        "target_ras": target_ras_pt,
        "snapped_target_ras": [round(v, 4) for v in lps_to_ras(snapped_target_lps.tolist())],
        "target_snap_distance_mm": round(snap_dist_mm, 4),
        "entry_source": entry_source,
        "entry_ras": entry_ras_pt,
        "wire_start_ras": wire_start_ras,
        "guide_mode": guide_mode,
        "guide_radius_mm": reported_guide_radius,
        "wire_requested": wire,
        "wire_resolved": str(env.wire),
        "device_radius_mm": round(float(env.device_radius_mm), 4),
        "wire_nodes": len(frames_out[0]["nodes_ras"]),
        "dt_s": round(float(replay["dt_s"]), 4),
        "max_steps": max_steps,
        "route_length_mm": round(float(env.L), 3),
        "route_polyline_ras": route_polyline_ras,
        "outcome": outcome,
        "hotspots": {
            "peak_wall_force": peak_wf_hotspot,
            "tightest_bend": tightest_bend_hotspot,
            "stalls": top_stalls,
        },
        "frames": stored_frames,
        "physics_disclosure": list(PHYSICS_DISCLOSURE),
    }
