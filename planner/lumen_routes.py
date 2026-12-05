"""Lumen-backed vascular tree extraction and geometric access-route ranking.

Runs exclusively inside the isolated ``.runtime/lumen-runtime`` environment
(where NumPy, SciPy, NiBabel, scikit-image, and ``seldinger-lumen`` are
installed). All API-facing coordinates are patient RAS millimeters; conversion
to and from Lumen's DICOM LPS frame happens explicitly at this module boundary.

All outputs are geometric pre-procedural planning diagnostics, never clinically
validated measurements, physiological flow predictions, or manufacturer-
calibrated device recommendations.
"""

from __future__ import annotations

import gzip
import heapq
import io
import json
import math
import os
import tempfile
import zlib
from pathlib import Path

import numpy as np

from planner.carm_geometry import angle_label, foreshortening_fraction, view_frame
from planner.lumen_contract import (
    LUMEN_ALGORITHM_VERSION,
    LUMEN_METHOD,
    LUMEN_SOURCE_COMMIT,
    MAX_CANDIDATE_ROUTES,
    MAX_GUIDE_RADIUS_MM,
    MAX_ROUTE_POINTS,
    MAX_TREE_EDGE_POINTS,
    MAX_TREE_EDGES,
    MIN_GUIDE_RADIUS_MM,
    affine_ras_to_lps,
    encoded,
    lps_to_ras,
    ras_to_lps,
)

MAX_TARGET_SNAP_MM = 25.0
MAX_ENTRY_SNAP_MM = 15.0
MIN_ROUTE_LENGTH_MM = 2.0
MAX_CACHE_COMPRESSED_BYTES = 16 * 1024 * 1024
MAX_CACHE_RAW_BYTES = 64 * 1024 * 1024
_GUIDE_AUTO_RADII_MM = (2.5, 5.0)
_MIN_DISTAL_WIRE_MM = 10.0
_N_THETA_SAMPLES = 16
_STEP_SAMPLE_MM = 0.5
_BEND_STEP_MM = 2.0
_JUNCTION_TANGENT_WINDOW_MM = 3.0
_PROPOSAL_PRIMARY_LIMIT = 120
_PROPOSAL_SECONDARY_LIMIT = 45
_PROPOSAL_TIE_PERCENT = 0.5


def _interp_frame(frame, s_values: np.ndarray) -> np.ndarray:
    s_clipped = np.clip(np.asarray(s_values, dtype=float), 0.0, frame.length)
    return np.column_stack(
        [np.interp(s_clipped, frame.cum_s, frame.points[:, axis]) for axis in range(3)]
    )


def _subsample_polyline(points: np.ndarray, max_points: int) -> list[list[float]]:
    """Reduce a polyline to at most ``max_points`` distinct adjacent points."""
    pts = np.asarray(points, dtype=float)
    if len(pts) < 2:
        raise ValueError("Polyline requires at least two points")
    # Drop duplicate adjacent vertices first.
    keep = [pts[0]]
    for pt in pts[1:]:
        if float(np.linalg.norm(pt - keep[-1])) > 1e-6:
            keep.append(pt)
    if len(keep) < 2:
        raise ValueError("Degenerate zero-length polyline")
    arr = np.asarray(keep, dtype=float)
    if len(arr) > max_points:
        seg = np.linalg.norm(arr[1:] - arr[:-1], axis=1)
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        targets = np.linspace(0.0, cum[-1], max_points)
        arr = np.column_stack([np.interp(targets, cum, arr[:, d]) for d in range(3)])
        # Preserve exact endpoints.
        arr[0] = keep[0]
        arr[-1] = keep[-1]
    dedup = [arr[0]]
    for pt in arr[1:]:
        if float(np.linalg.norm(pt - dedup[-1])) > 1e-6:
            dedup.append(pt)
    if len(dedup) < 2:
        raise ValueError("Degenerate subsampled polyline")
    return [[round(float(v), 4) for v in pt] for pt in dedup]


def _resample_uniform(points: np.ndarray, step_mm: float) -> np.ndarray:
    pts = np.asarray(points, dtype=float)
    seg = np.linalg.norm(pts[1:] - pts[:-1], axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    if total <= step_mm:
        return np.vstack([pts[0], pts[-1]])
    n = max(2, round(total / step_mm) + 1)
    s_grid = np.linspace(0.0, total, n)
    return np.column_stack([np.interp(s_grid, cum, pts[:, d]) for d in range(3)])


def _is_safe_regular_path(path: Path) -> bool:
    if path.is_symlink():
        return False
    return not any(parent.is_symlink() for parent in path.parents)


def _read_cached_asset(cache_path: Path, *, mask_sha256: str, grid_shape: list[int], affine_ras):
    from lumen.assets.schema import Asset

    if not cache_path.exists() or not _is_safe_regular_path(cache_path) or not cache_path.is_file():
        return None
    try:
        compressed = cache_path.read_bytes()
        if not 0 < len(compressed) <= MAX_CACHE_COMPRESSED_BYTES:
            return None
        with gzip.GzipFile(fileobj=io.BytesIO(compressed)) as stream:
            raw = stream.read(MAX_CACHE_RAW_BYTES + 1)
        if not 0 < len(raw) <= MAX_CACHE_RAW_BYTES:
            return None
        data = json.loads(raw.decode("utf-8"))
        if (
            not isinstance(data, dict)
            or data.get("algorithm_version") != LUMEN_ALGORITHM_VERSION
            or data.get("lumen_commit") != LUMEN_SOURCE_COMMIT
            or data.get("mask_sha256") != mask_sha256
            or data.get("grid_shape") != grid_shape
            or data.get("affine_ras") != affine_ras
        ):
            return None
        wall_error = data["wall_error_mm"]
        if not isinstance(wall_error, dict) or set(wall_error) != {"median_mm", "p95_mm", "max_mm"}:
            return None
        vals = [wall_error["median_mm"], wall_error["p95_mm"], wall_error["max_mm"]]
        if any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
            for v in vals
        ):
            return None
        if vals[1] + 1e-9 < vals[0] or vals[2] + 1e-9 < vals[1]:
            return None
        asset = Asset.from_dict(data["asset"])
        if not asset.edges or len(asset.edges) > MAX_TREE_EDGES:
            return None
        return asset, wall_error
    except (OSError, ValueError, KeyError, TypeError, EOFError, zlib.error, AttributeError):
        return None


def _write_cached_asset(
    cache_path: Path,
    *,
    mask_sha256: str,
    grid_shape: list[int],
    affine_ras,
    wall_error_mm: dict[str, float],
    asset,
) -> None:
    parent = cache_path.parent
    if any(p.is_symlink() for p in (parent, *parent.parents)):
        return
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if cache_path.is_symlink():
        return
    payload = encoded(
        {
            "algorithm_version": LUMEN_ALGORITHM_VERSION,
            "lumen_commit": LUMEN_SOURCE_COMMIT,
            "mask_sha256": mask_sha256,
            "grid_shape": grid_shape,
            "affine_ras": affine_ras,
            "wall_error_mm": wall_error_mm,
            "asset": asset.to_dict(),
        }
    ).encode("utf-8")
    fd, tmp_name = tempfile.mkstemp(prefix=".lumen-cache-", suffix=".tmp", dir=str(parent))
    tmp_path = Path(tmp_name)
    handle_owned = False
    try:
        os.chmod(tmp_path, 0o600)
        handle = os.fdopen(fd, "wb")
        handle_owned = True
        with handle:
            with gzip.GzipFile(fileobj=handle, mode="wb", mtime=0) as gz:
                gz.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, cache_path)
    except OSError:
        if not handle_owned:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _extract_wall_error(report: dict) -> dict[str, float]:
    wall = report.get("wall_error_mm")
    if not isinstance(wall, dict):
        raise TypeError("Lumen import did not produce wall_error_mm diagnostics")
    for key in ("source_to_lumen_mm", "lumen_to_source_mm"):
        stats = wall.get(key)
        if isinstance(stats, dict) and stats.get("n", 0) > 0:
            p50 = float(stats["p50"])
            p95 = float(stats["p95"])
            mx = float(stats["max"])
            if all(math.isfinite(v) and v >= 0.0 for v in (p50, p95, mx)):
                return {
                    "median_mm": round(p50, 4),
                    "p95_mm": round(max(p50, p95), 4),
                    "max_mm": round(max(p50, p95, mx), 4),
                }
    raise ValueError("Lumen wall_error_mm report contained no valid surface samples")


def extract_vascular_asset(
    vessel_mask: np.ndarray,
    affine_ras: np.ndarray,
    *,
    spatial_units: str = "mm",
    mask_sha256: str | None = None,
    cache_path: Path | None = None,
    voxel_mm: float | None = None,
    error_samples: int = 40_000,
):
    """Build or load a cached Lumen ``Asset`` from a binary uint8 vessel mask."""
    from lumen.assets.scan_import import LabelVolume, asset_from_vessel_mask

    if spatial_units != "mm":
        raise ValueError("Spatial units must be explicitly 'mm'")
    mask = np.asarray(vessel_mask)
    if mask.ndim != 3 or mask.dtype != np.uint8 or not np.isin(mask, [0, 1]).all():
        raise ValueError("Vessel mask must be a 3D binary uint8 array")
    if int(np.count_nonzero(mask)) < 8:
        raise ValueError("Vessel mask has too few foreground voxels")
    affine_arr = np.asarray(affine_ras, dtype=float)
    affine_list = [[float(v) for v in row] for row in affine_arr.tolist()]
    affine_lps = np.asarray(affine_ras_to_lps(affine_list), dtype=float)
    grid_shape = [int(n) for n in mask.shape]

    if cache_path is not None and mask_sha256 is not None:
        cached = _read_cached_asset(
            cache_path,
            mask_sha256=mask_sha256,
            grid_shape=grid_shape,
            affine_ras=affine_list,
        )
        if cached is not None:
            asset, wall_error = cached
            return asset, wall_error, True

    volume = LabelVolume(data=mask.astype(np.int32, copy=False), affine=affine_lps, names={})
    asset, report, _tris = asset_from_vessel_mask(
        volume,
        entry_mm=None,
        voxel_mm=voxel_mm,
        error_samples=error_samples,
    )
    if not asset.edges:
        raise ValueError("Lumen extracted an empty vascular tree")
    if len(asset.edges) > MAX_TREE_EDGES:
        raise ValueError("Extracted vascular tree exceeds edge budget")
    wall_error = _extract_wall_error(report)
    if cache_path is not None and mask_sha256 is not None:
        _write_cached_asset(
            cache_path,
            mask_sha256=mask_sha256,
            grid_shape=grid_shape,
            affine_ras=affine_list,
            wall_error_mm=wall_error,
            asset=asset,
        )
    return asset, wall_error, False


def _build_adjacency(tree):
    adj: dict[str, list[tuple[int, str, float]]] = {}
    for idx, edge in enumerate(tree.edges):
        length = float(edge.frame.length)
        adj.setdefault(edge.node_a, []).append((idx, edge.node_b, length))
        adj.setdefault(edge.node_b, []).append((idx, edge.node_a, length))
    return adj


def _dijkstra_path(
    adj,
    start_node: str,
    goal_node: str,
    *,
    banned_edges: set[int] | None = None,
    banned_nodes: set[str] | None = None,
) -> tuple[list[str], list[int], float] | None:
    banned_e = banned_edges or set()
    banned_n = banned_nodes or set()
    if start_node in banned_n or goal_node in banned_n:
        return None
    if start_node == goal_node:
        return [start_node], [], 0.0
    heap: list[tuple[float, str]] = [(0.0, start_node)]
    dist: dict[str, float] = {start_node: 0.0}
    prev: dict[str, tuple[str, int]] = {}
    while heap:
        cost, node = heapq.heappop(heap)
        if cost > dist.get(node, math.inf):
            continue
        if node == goal_node:
            nodes = [goal_node]
            edges: list[int] = []
            cur = goal_node
            while cur != start_node:
                p_node, e_idx = prev[cur]
                nodes.append(p_node)
                edges.append(e_idx)
                cur = p_node
            nodes.reverse()
            edges.reverse()
            return nodes, edges, cost
        for e_idx, nxt, weight in adj.get(node, ()):
            if e_idx in banned_e or nxt in banned_n:
                continue
            nxt_cost = cost + weight
            if nxt_cost + 1e-9 < dist.get(nxt, math.inf):
                dist[nxt] = nxt_cost
                prev[nxt] = (node, e_idx)
                heapq.heappush(heap, (nxt_cost, nxt))
    return None


def _k_shortest_simple_paths(
    adj,
    start_node: str,
    goal_node: str,
    *,
    k: int,
    banned_edges: set[int] | None = None,
) -> list[tuple[list[str], list[int]]]:
    """Yen's algorithm for up to ``k`` distinct simple paths by arc length."""
    base_banned = set(banned_edges or ())
    first = _dijkstra_path(adj, start_node, goal_node, banned_edges=base_banned)
    if first is None:
        return []
    accepted: list[tuple[list[str], list[int], float]] = [first]
    candidates: list[tuple[float, list[str], list[int]]] = []
    seen_edge_seqs = {tuple(first[1])}

    for _ in range(1, k):
        prev_nodes, prev_edges, _ = accepted[-1]
        for spur_idx in range(len(prev_edges)):
            spur_node = prev_nodes[spur_idx]
            root_nodes = prev_nodes[: spur_idx + 1]
            root_edges = prev_edges[:spur_idx]
            root_len = sum(
                w
                for u, e_i in zip(root_nodes[:-1], root_edges, strict=True)
                for idx, _v, w in adj[u]
                if idx == e_i
            )
            local_banned_edges = set(base_banned)
            for a_nodes, a_edges, _ in accepted:
                if len(a_edges) > spur_idx and a_edges[:spur_idx] == root_edges:
                    local_banned_edges.add(a_edges[spur_idx])
            local_banned_nodes = set(root_nodes[:-1])
            spur = _dijkstra_path(
                adj,
                spur_node,
                goal_node,
                banned_edges=local_banned_edges,
                banned_nodes=local_banned_nodes,
            )
            if spur is None:
                continue
            spur_nodes, spur_edges, spur_len = spur
            full_edges = root_edges + spur_edges
            key = tuple(full_edges)
            if key in seen_edge_seqs:
                continue
            seen_edge_seqs.add(key)
            full_nodes = root_nodes[:-1] + spur_nodes
            heapq.heappush(candidates, (root_len + spur_len, full_nodes, full_edges))
        if not candidates:
            break
        cost, nodes, edges = heapq.heappop(candidates)
        accepted.append((nodes, edges, cost))
    return [(nodes, edges) for nodes, edges, _ in accepted]


def _propose_working_view(segment_ras: list[tuple[float, float, float]]) -> dict:
    """Mirror ``web/src/carmGeometry.ts:proposeLowForeshorteningAngles``."""
    best_pct = math.inf
    scored: list[tuple[int, int, float]] = []
    for primary in range(-_PROPOSAL_PRIMARY_LIMIT, _PROPOSAL_PRIMARY_LIMIT + 1):
        for secondary in range(-_PROPOSAL_SECONDARY_LIMIT, _PROPOSAL_SECONDARY_LIMIT + 1):
            _u, _v, direction = view_frame(primary, secondary)
            pct = 100.0 * foreshortening_fraction(segment_ras, direction)
            scored.append((primary, secondary, pct))
            best_pct = min(best_pct, pct)
    chosen: tuple[int, int, float] | None = None
    for cand in scored:
        if cand[2] > best_pct + _PROPOSAL_TIE_PERCENT:
            continue
        cost = abs(cand[0]) + abs(cand[1])
        if (
            chosen is None
            or cost < abs(chosen[0]) + abs(chosen[1])
            or (cost == abs(chosen[0]) + abs(chosen[1]) and cand[2] < chosen[2])
        ):
            chosen = cand
    if chosen is None:
        raise ValueError("Unable to propose a working C-arm view")
    primary_deg, secondary_deg, pct = chosen
    return {
        "primary_deg": float(primary_deg),
        "secondary_deg": float(secondary_deg),
        "foreshortening_percent": round(float(pct), 2),
        "angle_label": angle_label(primary_deg, secondary_deg),
    }


def _tightest_bend(points_lps: np.ndarray) -> tuple[float | None, np.ndarray | None]:
    uniform = _resample_uniform(points_lps, _BEND_STEP_MM)
    if len(uniform) < 3:
        return None, None
    seg = np.diff(uniform, axis=0)
    lengths = np.linalg.norm(seg, axis=1)
    if not (lengths > 1e-6).all():
        return None, None
    tangents = seg / lengths[:, None]
    dots = np.clip(np.sum(tangents[1:] * tangents[:-1], axis=1), -1.0, 1.0)
    angles = np.arccos(dots)
    bent = np.where(angles > 1e-3)[0]
    if len(bent) == 0:
        return None, None
    radii = 0.5 * (lengths[bent] + lengths[bent + 1]) / angles[bent]
    min_pos = int(np.argmin(radii))
    vertex_idx = int(bent[min_pos]) + 1
    return float(radii[min_pos]), uniform[vertex_idx]


def _segment_tangent(points: np.ndarray, *, from_end: bool) -> np.ndarray:
    if len(points) < 2:
        raise ValueError("Segment requires at least two points")
    if from_end:
        # Measure over the last _JUNCTION_TANGENT_WINDOW_MM approaching points[-1].
        accum = 0.0
        idx = len(points) - 1
        while idx > 0 and accum < _JUNCTION_TANGENT_WINDOW_MM:
            accum += float(np.linalg.norm(points[idx] - points[idx - 1]))
            idx -= 1
        vec = points[-1] - points[idx]
    else:
        accum = 0.0
        idx = 0
        while idx < len(points) - 1 and accum < _JUNCTION_TANGENT_WINDOW_MM:
            accum += float(np.linalg.norm(points[idx + 1] - points[idx]))
            idx += 1
        vec = points[idx] - points[0]
    norm = float(np.linalg.norm(vec))
    if norm <= 1e-9:
        vec = points[-1] - points[0]
        norm = float(np.linalg.norm(vec))
    return vec / max(norm, 1e-12)


def _guide_parking_for_segments(
    seg_mean_radii: list[float],
    seg_lengths: list[float],
    seg_pts_lps: list[np.ndarray],
    total_length_mm: float,
    guide_radius_mm: float | None,
) -> dict:
    """Compute guide catheter parking station along a candidate route.

    Follows ``lumen.envs.tree_nav.guide_start`` / ``auto_guide_start``: a guide
    advances sequentially through full proximal route segments whose mean lumen
    radius over the traversed span is at least ``guide_radius_mm``, stopping at
    the first narrower segment or before the lesion's final vessel segment.
    """
    full_prefix_count = max(0, len(seg_mean_radii) - 1)

    def farthest_for_radius(radius_mm: float) -> tuple[int, float]:
        park_seg_end = 0
        dist_mm = 0.0
        running = 0.0
        for idx in range(full_prefix_count):
            if seg_mean_radii[idx] < radius_mm:
                break
            running += seg_lengths[idx]
            park_seg_end = idx + 1
            dist_mm = running
        return park_seg_end, dist_mm

    if guide_radius_mm is not None:
        mode = "explicit_mm"
        used_radius: float | None = float(guide_radius_mm)
        park_idx, dist_from_entry = farthest_for_radius(used_radius)
    else:
        mode = "auto"
        used_radius = None
        park_idx = 0
        dist_from_entry = 0.0
        for candidate_r in _GUIDE_AUTO_RADII_MM:
            idx, dist = farthest_for_radius(candidate_r)
            if idx > 0 and (total_length_mm - dist) >= _MIN_DISTAL_WIRE_MM:
                used_radius = float(candidate_r)
                park_idx = idx
                dist_from_entry = dist
                break

    if park_idx == 0:
        park_lps = seg_pts_lps[0][0]
    else:
        park_lps = seg_pts_lps[park_idx - 1][-1]
    dist_entry_rounded = round(float(dist_from_entry), 3)
    distal_rounded = round(max(0.0, float(total_length_mm - dist_from_entry)), 3)
    return {
        "mode": mode,
        "guide_radius_mm": used_radius,
        "park_ras": [round(v, 4) for v in lps_to_ras(park_lps.tolist())],
        "distance_from_entry_mm": dist_entry_rounded,
        "distal_micro_travel_mm": distal_rounded,
    }


def _extract_focus_segment_ras(
    points_lps: np.ndarray,
    focus_lps: np.ndarray,
    *,
    half_window_mm: float = 5.0,
) -> list[tuple[float, float, float]]:
    seg = np.linalg.norm(points_lps[1:] - points_lps[:-1], axis=1)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    dists = np.linalg.norm(points_lps - focus_lps[None, :], axis=1)
    center_s = float(cum[int(np.argmin(dists))])
    lo = max(0.0, center_s - half_window_mm)
    hi = min(float(cum[-1]), center_s + half_window_mm)
    if hi - lo < 1.0:
        lo = max(0.0, float(cum[-1]) - 2.0 * half_window_mm)
        hi = float(cum[-1])
    sample_s = np.linspace(lo, hi, 7)
    pts_lps = np.column_stack([np.interp(sample_s, cum, points_lps[:, d]) for d in range(3)])
    out: list[tuple[float, float, float]] = []
    for pt in pts_lps:
        ras = lps_to_ras(pt.tolist())
        if not out or math.dist(out[-1], ras) > 1e-6:
            out.append(ras)
    if len(out) < 2:
        out = [lps_to_ras(points_lps[0].tolist()), lps_to_ras(points_lps[-1].tolist())]
    return out


def _evaluate_route_segments(
    tree,
    *,
    entry_node_id: str,
    entry_source: str,
    segments: list[tuple[int, float, float]],
    shared_nodes: list[str],
    guide_radius_mm: float | None,
) -> dict | None:
    """Compute geometric metrics and transparent score for one candidate route."""
    thetas = np.linspace(0.0, 2.0 * math.pi, _N_THETA_SAMPLES, endpoint=False)
    seg_pts_lps: list[np.ndarray] = []
    seg_lengths: list[float] = []
    seg_mean_radii: list[float] = []
    all_pts: list[np.ndarray] = []
    station_min_diam: list[float] = []
    station_med_diam: list[float] = []
    station_pts: list[np.ndarray] = []

    for idx, (ei, s0, s1) in enumerate(segments):
        edge = tree.edges[ei]
        span = abs(s1 - s0)
        n_steps = max(2, math.ceil(span / _STEP_SAMPLE_MM) + 1)
        s_grid = np.linspace(s0, s1, n_steps)
        pts = _interp_frame(edge.frame, s_grid)
        seg_pts_lps.append(pts)
        seg_len = float(np.sum(np.linalg.norm(pts[1:] - pts[:-1], axis=1)))
        seg_lengths.append(seg_len)

        # Sample branch-blended cross-section radii around circumference.
        radii = tree.blended_R_grid(ei, s_grid, thetas)
        seg_mean_radii.append(float(np.mean(radii)))
        d_min = 2.0 * np.min(radii, axis=1)
        d_med = 2.0 * np.median(radii, axis=1)

        start_offset = 0 if idx == 0 else 1
        all_pts.append(pts[start_offset:])
        station_min_diam.extend(float(v) for v in d_min[start_offset:])
        station_med_diam.extend(float(v) for v in d_med[start_offset:])
        station_pts.extend(pts[start_offset:])

    full_lps = np.vstack(all_pts)
    length_mm = float(np.sum(np.linalg.norm(full_lps[1:] - full_lps[:-1], axis=1)))
    chord_mm = float(np.linalg.norm(full_lps[-1] - full_lps[0]))
    if length_mm < MIN_ROUTE_LENGTH_MM or chord_mm <= 1e-6:
        return None
    tortuosity = max(1.0, length_mm / chord_mm)

    min_diams = np.asarray(station_min_diam, dtype=float)
    med_diams = np.asarray(station_med_diam, dtype=float)
    if not np.isfinite(min_diams).all() or not np.isfinite(med_diams).all():
        return None
    narrow_idx = int(np.argmin(min_diams))
    min_diam_mm = float(min_diams[narrow_idx])
    if min_diam_mm <= 1e-6:
        return None
    median_diam_mm = max(min_diam_mm, float(np.median(med_diams)))
    narrowest_ras = [round(v, 4) for v in lps_to_ras(station_pts[narrow_idx].tolist())]

    bend_r, bend_lps = _tightest_bend(full_lps)
    bend_r_out = round(float(bend_r), 3) if bend_r is not None else None
    bend_ras_out = (
        [round(v, 4) for v in lps_to_ras(bend_lps.tolist())] if bend_lps is not None else None
    )

    # Junction takeoff deflection angles along degree >= 3 branch nodes.
    junction_angles: list[tuple[float, np.ndarray]] = []
    for j_idx, nid in enumerate(shared_nodes):
        if tree._degree.get(nid, 0) < 3:
            continue
        t_in = _segment_tangent(seg_pts_lps[j_idx], from_end=True)
        t_out = _segment_tangent(seg_pts_lps[j_idx + 1], from_end=False)
        deg = math.degrees(math.acos(float(np.clip(np.dot(t_in, t_out), -1.0, 1.0))))
        junction_angles.append((deg, seg_pts_lps[j_idx][-1]))

    junction_count = len(junction_angles)
    if junction_count > 0:
        worst_deg, worst_j_lps = max(junction_angles, key=lambda item: item[0])
        worst_j_deg_out: float | None = round(float(worst_deg), 2)
        worst_j_ras_out: list[float] | None = [
            round(v, 4) for v in lps_to_ras(worst_j_lps.tolist())
        ]
    else:
        worst_j_lps = None
        worst_j_deg_out = None
        worst_j_ras_out = None

    guide_parking = _guide_parking_for_segments(
        seg_mean_radii,
        seg_lengths,
        seg_pts_lps,
        length_mm,
        guide_radius_mm,
    )

    if worst_j_lps is not None:
        focus_kind = "worst_junction"
        focus_lps = worst_j_lps
    elif bend_lps is not None:
        focus_kind = "tightest_bend"
        focus_lps = bend_lps
    else:
        focus_kind = "target_segment"
        focus_lps = full_lps[-1]
    focus_seg_ras = _extract_focus_segment_ras(full_lps, focus_lps)
    working_angles = _propose_working_view(focus_seg_ras)
    working_view = {
        "focus_kind": focus_kind,
        "isocenter_ras": [round(v, 4) for v in lps_to_ras(focus_lps.tolist())],
        **working_angles,
    }

    # Transparent composite score (lower = simpler geometric access).
    length_term = round(length_mm / 100.0, 6)
    caliber_term = round(max(0.0, 2.0 / max(min_diam_mm, 0.2) - 0.5), 6)
    tortuosity_term = round(2.5 * max(0.0, tortuosity - 1.0), 6)
    bend_term = 0.0 if bend_r is None else round(4.0 / max(bend_r, 0.5), 6)
    junction_term = 0.0 if worst_j_deg_out is None else round(2.0 * (worst_j_deg_out / 90.0), 6)
    score_components = {
        "length_term": length_term,
        "caliber_term": caliber_term,
        "tortuosity_term": tortuosity_term,
        "bend_term": bend_term,
        "junction_term": junction_term,
    }
    score = round(sum(score_components.values()), 6)

    polyline_ras = _subsample_polyline(
        np.asarray([lps_to_ras(pt.tolist()) for pt in full_lps], dtype=float),
        MAX_ROUTE_POINTS,
    )
    return {
        "entry_node_id": entry_node_id,
        "entry_ras": [round(v, 4) for v in lps_to_ras(full_lps[0].tolist())],
        "entry_source": entry_source,
        "edge_ids": [tree.edges[ei].id for ei, _a, _b in segments],
        "polyline_ras": polyline_ras,
        "length_mm": round(length_mm, 3),
        "chord_mm": round(chord_mm, 3),
        "tortuosity_index": round(tortuosity, 4),
        "min_lumen_diameter_mm": round(min_diam_mm, 3),
        "median_lumen_diameter_mm": round(median_diam_mm, 3),
        "narrowest_point_ras": narrowest_ras,
        "tightest_bend_radius_mm": bend_r_out,
        "tightest_bend_point_ras": bend_ras_out,
        "junction_count": junction_count,
        "worst_junction_angle_deg": worst_j_deg_out,
        "worst_junction_ras": worst_j_ras_out,
        "guide_parking": guide_parking,
        "working_view": working_view,
        "score": score,
        "score_components": score_components,
    }


_CAUDAL_ACCESS_SLAB_MM = 15.0


def _candidate_entries(tree, asset, target_lps: np.ndarray, *, max_routes: int) -> list[str]:
    """Select caudal leaf access nodes, matching Lumen's ``access_nodes`` slab rule.

    Only free ends (degree 1) within ``_CAUDAL_ACCESS_SLAB_MM`` of the most
    caudal point of the tree are admitted as automatic access entries, preventing
    distal superior vessel tips near the lesion from being treated as inlets.
    """
    spawn = asset.device_spawn.node_id
    z_low = min(float(pos[2]) for pos in tree._node_pos.values())
    caudal_leaves = [
        node.id
        for node in asset.nodes
        if tree._degree.get(node.id, 0) == 1
        and float(tree._node_pos[node.id][2]) - z_low <= _CAUDAL_ACCESS_SLAB_MM
        and float(np.linalg.norm(tree._node_pos[node.id] - target_lps)) >= MIN_ROUTE_LENGTH_MM
    ]
    caudal_leaves.sort(
        key=lambda nid: (
            round(float(tree._node_pos[nid][2]), 3),
            -float(np.linalg.norm(tree._node_pos[nid] - target_lps)),
            nid,
        )
    )
    ordered: list[str] = []
    if (
        spawn in tree._node_pos
        and float(np.linalg.norm(tree._node_pos[spawn] - target_lps)) >= MIN_ROUTE_LENGTH_MM
    ):
        ordered.append(spawn)
    for nid in caudal_leaves:
        if nid not in ordered:
            ordered.append(nid)
    return ordered[: max(6, max_routes * 2)]


def _tree_summary(tree, cache_hit: bool) -> dict:
    edges_out = []
    total_len = 0.0
    for edge in tree.edges:
        length = float(edge.frame.length)
        total_len += length
        med_diam = float(2.0 * np.median(edge.lf.R))
        pts_ras = np.asarray([lps_to_ras(pt.tolist()) for pt in edge.frame.points], dtype=float)
        edges_out.append(
            {
                "edge_id": edge.id,
                "node_a": edge.node_a,
                "node_b": edge.node_b,
                "length_mm": round(length, 3),
                "median_diameter_mm": round(med_diam, 3),
                "polyline_ras": _subsample_polyline(pts_ras, MAX_TREE_EDGE_POINTS),
            }
        )
    return {
        "node_count": len(tree._node_pos),
        "edge_count": len(tree.edges),
        "total_length_mm": round(total_len, 3),
        "cache_hit": bool(cache_hit),
        "edges": edges_out,
    }


def _segments_from_node_path(tree, node_path: list[str], edge_path: list[int]):
    segments: list[tuple[int, float, float]] = []
    for k, ei in enumerate(edge_path):
        edge = tree.edges[ei]
        if edge.node_a == node_path[k]:
            segments.append((ei, 0.0, edge.frame.length))
        else:
            segments.append((ei, edge.frame.length, 0.0))
    return segments


def rank_access_routes(
    vessel_mask: np.ndarray,
    affine_ras: np.ndarray,
    *,
    target_ras,
    entry_ras=None,
    guide_radius_mm: float | None = None,
    max_routes: int = 3,
    spatial_units: str = "mm",
    mask_sha256: str | None = None,
    cache_path: Path | None = None,
    voxel_mm: float | None = None,
    error_samples: int = 40_000,
) -> dict:
    """Extract a Lumen ``VascularTree`` and rank candidate access routes in RAS mm."""
    from lumen.core.tree import VascularTree

    if type(max_routes) is not int or not 1 <= max_routes <= MAX_CANDIDATE_ROUTES:
        raise ValueError(f"max_routes must be an integer between 1 and {MAX_CANDIDATE_ROUTES}")
    if guide_radius_mm is not None:
        if (
            isinstance(guide_radius_mm, bool)
            or not isinstance(guide_radius_mm, (int, float))
            or not math.isfinite(guide_radius_mm)
            or not MIN_GUIDE_RADIUS_MM <= float(guide_radius_mm) <= MAX_GUIDE_RADIUS_MM
        ):
            raise ValueError("guide_radius_mm is out of range")
        guide_radius_mm = float(guide_radius_mm)

    target_ras_pt = [round(v, 4) for v in lps_to_ras(ras_to_lps(target_ras))]
    target_lps = np.asarray(ras_to_lps(target_ras), dtype=float)
    entry_lps = np.asarray(ras_to_lps(entry_ras), dtype=float) if entry_ras is not None else None

    asset, wall_error_mm, cache_hit = extract_vascular_asset(
        vessel_mask,
        affine_ras,
        spatial_units=spatial_units,
        mask_sha256=mask_sha256,
        cache_path=cache_path,
        voxel_mm=voxel_mm,
        error_samples=error_samples,
    )
    tree = VascularTree(asset)
    target_proj = tree.project(target_lps)
    t_ei = target_proj.edge_index
    t_edge = tree.edges[t_ei]
    t_s = float(np.clip(target_proj.s, 0.0, t_edge.frame.length))
    snapped_target_lps = _interp_frame(t_edge.frame, np.array([t_s]))[0]
    snap_dist_mm = float(np.linalg.norm(target_lps - snapped_target_lps))
    if snap_dist_mm > MAX_TARGET_SNAP_MM:
        raise ValueError("Target point is too far from the extracted vascular tree")

    adj = _build_adjacency(tree)
    raw_candidates: list[dict] = []
    seen_keys: set[tuple[str, tuple[str, ...], float]] = set()

    def add_evaluated(entry_node_id: str, entry_source: str, segments, shared_nodes):
        if not segments:
            return
        key = (
            entry_node_id,
            tuple(tree.edges[ei].id for ei, _a, _b in segments),
            round(float(segments[-1][1]), 2),
        )
        if key in seen_keys:
            return
        evaluated = _evaluate_route_segments(
            tree,
            entry_node_id=entry_node_id,
            entry_source=entry_source,
            segments=segments,
            shared_nodes=shared_nodes,
            guide_radius_mm=guide_radius_mm,
        )
        if evaluated is not None:
            seen_keys.add(key)
            raw_candidates.append(evaluated)

    def routes_from_start_node(start_node: str, entry_source: str, k_per_end: int):
        # Approach target_edge through either endpoint without traversing target_edge twice.
        approaches = [
            (t_edge.node_a, t_edge.node_b, 0.0, t_s),
            (t_edge.node_b, t_edge.node_a, t_edge.frame.length, t_s),
        ]
        for end_node, other_end, seg_start, seg_end in approaches:
            banned_nodes = (
                {other_end}
                if abs(seg_end - seg_start) > 1e-3 and other_end != start_node
                else set()
            )
            paths = _k_shortest_simple_paths(
                adj,
                start_node,
                end_node,
                k=k_per_end,
                banned_edges={t_ei},
            )
            for node_path, edge_path in paths:
                if banned_nodes and any(n in banned_nodes for n in node_path):
                    continue
                segs = _segments_from_node_path(tree, node_path, edge_path)
                shared = list(node_path[1:-1])
                if abs(seg_end - seg_start) > 1e-3:
                    if segs:
                        shared.append(end_node)
                    segs.append((t_ei, seg_start, seg_end))
                add_evaluated(start_node, entry_source, segs, shared)

    if entry_lps is not None:
        entry_proj = tree.project(entry_lps)
        e_ei = entry_proj.edge_index
        e_edge = tree.edges[e_ei]
        e_s = float(np.clip(entry_proj.s, 0.0, e_edge.frame.length))
        snapped_entry_lps = _interp_frame(e_edge.frame, np.array([e_s]))[0]
        if float(np.linalg.norm(entry_lps - snapped_entry_lps)) > MAX_ENTRY_SNAP_MM:
            raise ValueError("Entry point is too far from the extracted vascular tree")
        if float(np.linalg.norm(snapped_entry_lps - snapped_target_lps)) < MIN_ROUTE_LENGTH_MM:
            raise ValueError("Entry and target points snap to the same vessel location")
        # Direct segment if entry and target share an edge.
        if e_ei == t_ei and abs(t_s - e_s) >= MIN_ROUTE_LENGTH_MM:
            entry_id = e_edge.node_a if e_s <= 0.5 * e_edge.frame.length else e_edge.node_b
            add_evaluated(entry_id, "operator", [(e_ei, e_s, t_s)], [])
        # Also explore paths exiting through either end of entry_edge (e.g. loops or branches).
        for exit_node, other_entry_end, s_exit in (
            (e_edge.node_a, e_edge.node_b, 0.0),
            (e_edge.node_b, e_edge.node_a, e_edge.frame.length),
        ):
            approaches = [
                (t_edge.node_a, t_edge.node_b, 0.0, t_s),
                (t_edge.node_b, t_edge.node_a, t_edge.frame.length, t_s),
            ]
            for end_node, other_target_end, seg_start, seg_end in approaches:
                if e_ei == t_ei and exit_node == end_node:
                    # Do not bounce backward and forward on the same edge.
                    continue
                banned = {e_ei, t_ei}
                paths = _k_shortest_simple_paths(
                    adj,
                    exit_node,
                    end_node,
                    k=max_routes,
                    banned_edges=banned,
                )
                for node_path, edge_path in paths:
                    if e_ei == t_ei and not edge_path:
                        continue
                    interior = node_path[1:-1]
                    if abs(s_exit - e_s) > 1e-3 and other_entry_end in interior:
                        continue
                    if abs(seg_end - seg_start) > 1e-3 and other_target_end in interior:
                        continue
                    segs: list[tuple[int, float, float]] = []
                    shared: list[str] = []
                    if abs(s_exit - e_s) > 1e-3:
                        segs.append((e_ei, e_s, s_exit))
                    mid_segs = _segments_from_node_path(tree, node_path, edge_path)
                    if mid_segs:
                        if segs:
                            shared.append(exit_node)
                        segs.extend(mid_segs)
                        shared.extend(node_path[1:-1])
                    if abs(seg_end - seg_start) > 1e-3:
                        if segs:
                            shared.append(end_node)
                        segs.append((t_ei, seg_start, seg_end))
                    add_evaluated(exit_node, "operator", segs, shared)
    else:
        entry_nodes = _candidate_entries(tree, asset, snapped_target_lps, max_routes=max_routes)
        for nid in entry_nodes:
            routes_from_start_node(nid, "auto_caudal", k_per_end=max(2, max_routes))

    if not raw_candidates:
        raise ValueError("No connected access route reached the target on the vascular tree")

    raw_candidates.sort(
        key=lambda r: (
            r["score"],
            r["length_mm"],
            r["entry_node_id"],
            tuple(r["edge_ids"]),
        )
    )
    ranked = []
    for idx, route in enumerate(raw_candidates[:max_routes], start=1):
        ranked.append({"rank": idx, **route})

    return {
        "method": LUMEN_METHOD,
        "lumen_commit": LUMEN_SOURCE_COMMIT,
        "clinical_validation": False,
        "device_calibrated": False,
        "operator_confirmation_required": True,
        "spatial_units": "mm",
        "coordinate_system": "RAS",
        "grid_shape": [int(n) for n in vessel_mask.shape],
        "target_ras": target_ras_pt,
        "snapped_target_ras": [round(v, 4) for v in lps_to_ras(snapped_target_lps.tolist())],
        "target_snap_distance_mm": round(snap_dist_mm, 4),
        "wall_error_mm": wall_error_mm,
        "tree_summary": _tree_summary(tree, cache_hit),
        "routes": ranked,
    }
