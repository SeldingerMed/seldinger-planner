"""Lumen Phase 3 interactive navigation session engine (Newton/Warp CPU solver).

Runs exclusively inside the isolated ``.runtime/lumen-solver-runtime``
environment. Wraps Lumen's ``TreeNavEnv`` and ``lumen.agent.session.Session``
over the patient's cached branching ``VascularTree`` (reusing Phase 1/2 cache
and RMF-compensated edge splitting), providing interactive push/pull/rotate
moves, zero-step C-arm road-map fluoroscopy view adjustments, simulator-judged
finish evaluation, and RAS coordinate conversion at the boundary.

All outputs are non-clinical, uncalibrated simulation diagnostics.
"""

from __future__ import annotations

import base64
import math
from pathlib import Path

import numpy as np

from planner.carm_geometry import angle_label
from planner.lumen_contract import (
    LUMEN_SOURCE_COMMIT,
    MAX_GUIDE_RADIUS_MM,
    MAX_ROUTE_POINTS,
    MIN_GUIDE_RADIUS_MM,
    _point3,
    lps_to_ras,
    ras_to_lps,
)
from planner.lumen_replay import (
    _resolve_auto_guide_radius_mm,
    _split_asset_at_sites,
)
from planner.lumen_replay_contract import (
    MAX_ENTRY_SNAP_MM,
    MAX_TARGET_SNAP_MM,
    NEWTON_SOURCE_COMMIT,
    PHYSICS_DISCLOSURE,
    WIRE_PRESETS,
)
from planner.lumen_routes import (
    MIN_ROUTE_LENGTH_MM,
    _candidate_entries,
    _interp_frame,
    _subsample_polyline,
    extract_vascular_asset,
)
from planner.lumen_session_contract import (
    DEFAULT_SESSION_MAX_STEPS,
    FLUORO_IMAGE_SIZE,
    LUMEN_SESSION_METHOD,
    MAX_ADVANCE_MM,
    MAX_CRA_DEG,
    MAX_FIELD_MM,
    MAX_LAO_DEG,
    MAX_ROTATE_DEG,
    MAX_SESSION_MAX_STEPS,
    MIN_CRA_DEG,
    MIN_FIELD_MM,
    MIN_LAO_DEG,
    MIN_SESSION_MAX_STEPS,
)


def _checked_float(value, lo: float, hi: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"Invalid {label}")
    fval = float(value)
    if not lo <= fval <= hi:
        raise ValueError(f"Out-of-range {label}")
    return fval


class InteractiveNavSession:
    """Stateful interactive wire rehearsal bound to one accepted vessel mask."""

    def __init__(
        self,
        vessel_mask: np.ndarray,
        affine_ras: np.ndarray,
        *,
        job_sha256: str,
        target_ras,
        entry_ras=None,
        wire: str = "auto",
        guide_radius_mm: float | None = None,
        max_steps: int = DEFAULT_SESSION_MAX_STEPS,
        initial_lao_deg: float = 0.0,
        initial_cra_deg: float = 0.0,
        spatial_units: str = "mm",
        mask_sha256: str | None = None,
        cache_path: Path | None = None,
        voxel_mm: float | None = None,
        error_samples: int = 40_000,
    ):
        import warp as wp
        from lumen.agent import render
        from lumen.agent.session import AgentTask, Session
        from lumen.core.tree import VascularTree
        from lumen.envs.tree_nav import MIN_WIRE_NODES, TreeNavEnv, _wire_fit
        from lumen.viewer.record import _WireTrack, tightest_bend_mm

        wp.config.log_level = getattr(wp, "LOG_WARNING", 30)
        self._warp_version = str(wp.__version__)
        self._compute_tightest_bend_mm = tightest_bend_mm
        self._render = render

        if wire not in WIRE_PRESETS:
            raise ValueError(f"wire must be one of {WIRE_PRESETS}")
        if (
            type(max_steps) is not int
            or not MIN_SESSION_MAX_STEPS <= max_steps <= MAX_SESSION_MAX_STEPS
        ):
            raise ValueError(
                f"max_steps must be an integer between {MIN_SESSION_MAX_STEPS} and {MAX_SESSION_MAX_STEPS}"
            )
        if guide_radius_mm is not None:
            guide_radius_mm = _checked_float(
                guide_radius_mm, MIN_GUIDE_RADIUS_MM, MAX_GUIDE_RADIUS_MM, "guide_radius_mm"
            )
        init_lao = _checked_float(initial_lao_deg, MIN_LAO_DEG, MAX_LAO_DEG, "initial_lao_deg")
        init_cra = _checked_float(initial_cra_deg, MIN_CRA_DEG, MAX_CRA_DEG, "initial_cra_deg")

        validated_target = _point3(target_ras, "target_ras")
        validated_entry = _point3(entry_ras, "entry_ras") if entry_ras is not None else None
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
        if not math.isfinite(snap_dist_mm) or snap_dist_mm > MAX_TARGET_SNAP_MM:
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
            candidates = _candidate_entries(
                split_tree, split_asset, snapped_target_lps, max_routes=5
            )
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

        task = AgentTask(
            name="planner-interactive",
            case="patient-vessel-tree",
            target=target_node_id,
            tier="interactive",
            max_steps=max_steps,
            max_calls=max(400, max_steps * 4),
        )
        self._session = Session(task, agent="operator", size=FLUORO_IMAGE_SIZE, env=env, seed=0)
        self._session.view = render.View(
            init_lao,
            init_cra,
            self._session._home,
            self._session._home_field,
            FLUORO_IMAGE_SIZE,
        )

        self._job_sha256 = job_sha256
        self._grid_shape = [int(n) for n in vessel_mask.shape]
        self._tree_cache_hit = bool(cache_hit)
        self._wall_error_mm = wall_error_mm
        self._target_ras = [round(v, 4) for v in validated_target]
        self._snapped_target_ras = [round(v, 4) for v in lps_to_ras(snapped_target_lps.tolist())]
        self._target_snap_distance_mm = round(snap_dist_mm, 4)
        self._entry_source = entry_source
        self._entry_ras = [
            round(v, 4) for v in lps_to_ras(split_tree._node_pos[start_node_id].tolist())
        ]
        self._guide_mode = "auto" if guide_radius_mm is None else "explicit_mm"
        self._guide_radius_mm = reported_guide_radius
        self._wire_requested = wire
        self._max_steps = max_steps

        route_pts_lps = np.asarray(env.route_frame.points, dtype=float)
        route_pts_ras = np.asarray([lps_to_ras(pt.tolist()) for pt in route_pts_lps], dtype=float)
        self._route_polyline_ras = _subsample_polyline(route_pts_ras, MAX_ROUTE_POINTS)
        self._wire_start_ras = list(self._route_polyline_ras[0])

        init_nodes = np.asarray(env.sim.body_positions(), dtype=float)
        if not np.isfinite(init_nodes).all() or len(init_nodes) < 2:
            raise RuntimeError("Wire initial pose is not finite")
        self._wire_nodes = len(init_nodes)
        self._last_good_nodes_lps = init_nodes.copy()
        self._track = _WireTrack(env)

        init_dist = abs(float(env._features()["s"]) - float(env.target_s))
        self._last_left_mm = round(max(0.0, init_dist), 2)
        self._last_wire_fed_mm = 0.0
        self._last_overlap_mm = 0.0
        self._last_wall_n = 0.0
        self._last_off_route = False
        self._last_hub_deg = 0.0
        self._last_tip_deg = 0.0
        self._last_torque_lag_deg = 0.0
        self._max_torque_lag_deg = 0.0
        self._last_bend_r_mm = tightest_bend_mm(init_nodes)
        self._tightest_bend_mm = self._last_bend_r_mm
        self._diverged = False
        self._command_count = 0
        self._last_message = "Interactive session ready."
        self._cached_fluoro_key: tuple | None = None
        self._cached_fluoro_b64: str | None = None

    def _sync_after_step(self) -> None:
        env = self._session.env
        info = self._session.info
        if info.get("diverged"):
            self._diverged = True
            if not self._session.done:
                self._session._end("diverged")
            return
        pos = np.asarray(env.sim.body_positions(), dtype=float)
        if not np.isfinite(pos).all():
            self._diverged = True
            if not self._session.done:
                self._session._end("diverged")
            return
        self._last_good_nodes_lps = pos.copy()
        fed_now = float(self._session._base_s() - self._session._start_s)
        if math.isfinite(fed_now):
            self._last_wire_fed_mm = round(fed_now, 2)
        self._last_left_mm = round(max(0.0, float(info.get("dist", self._last_left_mm))), 2)
        self._last_overlap_mm = round(max(0.0, float(info.get("max_pen", 0.0))), 3)
        self._last_wall_n = round(max(0.0, float(info.get("wall_force_n", 0.0))), 5)
        self._last_off_route = bool(info.get("off_route", False))
        self._last_hub_deg = round(float(math.degrees(info.get("hub_turn", 0.0))), 1)
        self._last_tip_deg = round(float(self._track.tip_deg(info.get("tip_roll"))), 1)
        self._last_torque_lag_deg = round(abs(self._last_hub_deg - self._last_tip_deg), 1)
        self._max_torque_lag_deg = max(self._max_torque_lag_deg, self._last_torque_lag_deg)
        bend = self._compute_tightest_bend_mm(pos)
        self._last_bend_r_mm = bend
        if bend is not None:
            self._tightest_bend_mm = (
                bend if self._tightest_bend_mm is None else min(self._tightest_bend_mm, bend)
            )

    def move(self, advance_mm: float, rotate_deg: float) -> dict:
        adv = _checked_float(advance_mm, -MAX_ADVANCE_MM, MAX_ADVANCE_MM, "advance_mm")
        rot = _checked_float(rotate_deg, -MAX_ROTATE_DEG, MAX_ROTATE_DEG, "rotate_deg")
        if self._session.done:
            self._last_message = "Session has already ended."
            return self.snapshot()
        if adv == 0.0 and rot == 0.0:
            self._last_message = "No wire movement requested."
            return self.snapshot()
        env = self._session.env
        step_mm = float(env.max_insertion)
        twist = math.radians(rot)
        n = max(
            1,
            math.ceil(abs(adv) / step_mm - 1e-9),
            math.ceil(abs(twist) / float(env.max_twist) - 1e-9),
        )
        action = [
            round(adv / n / step_mm, 6),
            round(twist / n / float(env.max_twist), 6),
        ]
        self._command_count += 1
        for _ in range(n):
            ended = self._session.act(action)
            self._sync_after_step()
            if ended:
                break
        if self._session.done:
            outcome = self._session.episode.outcome
            self._last_message = (
                "Target reached."
                if outcome.get("reached")
                else f"Session ended ({outcome.get('ended_by', 'stopped')})."
            )
        else:
            self._last_message = f"Moved {adv:+.1f} mm, turned {rot:+.0f} deg."
        return self.snapshot()

    def set_view(
        self,
        lao_deg: float,
        cra_deg: float,
        field_mm: float | None = None,
    ) -> dict:
        lao = _checked_float(lao_deg, MIN_LAO_DEG, MAX_LAO_DEG, "lao_deg")
        cra = _checked_float(cra_deg, MIN_CRA_DEG, MAX_CRA_DEG, "cra_deg")
        current_view = self._session.view
        fld = (
            float(current_view.field_mm)
            if field_mm is None
            else _checked_float(field_mm, MIN_FIELD_MM, MAX_FIELD_MM, "field_mm")
        )
        if fld < self._session._home_field:
            center = tuple(float(x) for x in self._last_good_nodes_lps[-1])
        else:
            center = self._session._home
        self._session.view = self._render.View(lao, cra, center, fld, FLUORO_IMAGE_SIZE)
        self._last_message = f"C-arm set to {angle_label(lao, cra)} ({fld:.0f} mm field)."
        return self.snapshot()

    def finish(self, reached: bool) -> dict:
        if type(reached) is not bool:
            raise ValueError("reached must be a boolean")
        if not self._session.done:
            self._command_count += 1
            self._session._end("claimed" if reached else "gave up", claimed=reached)
        outcome = self._session.episode.outcome
        if outcome.get("false_claim"):
            self._last_message = "Attempt ended: tip had not reached target (false claim)."
        elif outcome.get("reached"):
            self._last_message = "Attempt ended: simulator confirmed target reached."
        else:
            self._last_message = f"Attempt ended ({outcome.get('ended_by', 'stopped')})."
        return self.snapshot()

    def snapshot(self) -> dict:
        sess = self._session
        env = sess.env
        sim_pos = np.asarray(env.sim.body_positions(), dtype=float)
        sim_finite = bool(np.isfinite(sim_pos).all())
        if not sim_finite:
            self._diverged = True
            if not sess.done:
                sess._end("diverged")
        outcome = sess.episode.outcome if sess.done else {}
        span = max(float(env.L) - sess._tip0, 1e-6)
        diverged = bool(self._diverged or outcome.get("ended_by") == "diverged" or not sim_finite)
        reached = bool(outcome.get("reached", False)) if (sess.done and not diverged) else False
        progress = (
            1.0
            if reached
            else round(float(np.clip((env._tip_best - sess._tip0) / span, 0.0, 1.0)), 3)
        )
        nodes_ras = [
            [round(v, 4) for v in lps_to_ras(pt.tolist())] for pt in self._last_good_nodes_lps
        ]
        view = sess.view
        lao_r = round(float(view.lao), 2)
        cra_r = round(float(view.cra), 2)
        field_r = round(float(view.field_mm), 1)
        fluoro_b64: str | None = None
        if not diverged:
            fluoro_key = (
                lao_r,
                cra_r,
                field_r,
                tuple(round(float(c), 4) for c in view.center),
                int(env.steps),
                tuple(tuple(pt) for pt in nodes_ras),
            )
            if self._cached_fluoro_key == fluoro_key and self._cached_fluoro_b64 is not None:
                fluoro_b64 = self._cached_fluoro_b64
            else:
                png_bytes = sess.image()
                fluoro_b64 = base64.b64encode(png_bytes).decode("ascii")
                self._cached_fluoro_key = fluoro_key
                self._cached_fluoro_b64 = fluoro_b64
            fed_now = float(sess._base_s() - sess._start_s)
            if math.isfinite(fed_now):
                self._last_wire_fed_mm = round(fed_now, 2)
        wire_fed = self._last_wire_fed_mm
        sess_pen = float(sess._pen)
        sess_peak = float(sess._peak_n)
        max_overlap = max(
            round(sess_pen, 3) if math.isfinite(sess_pen) else 0.0,
            self._last_overlap_mm,
        )
        peak_wall = max(
            round(sess_peak, 5) if math.isfinite(sess_peak) else 0.0,
            self._last_wall_n,
        )

        return {
            "job_sha256": self._job_sha256,
            "method": LUMEN_SESSION_METHOD,
            "lumen_commit": LUMEN_SOURCE_COMMIT,
            "newton_commit": NEWTON_SOURCE_COMMIT,
            "warp_version": self._warp_version,
            "clinical_validation": False,
            "device_calibrated": False,
            "operator_confirmation_required": True,
            "spatial_units": "mm",
            "coordinate_system": "RAS",
            "grid_shape": list(self._grid_shape),
            "tree_cache_hit": self._tree_cache_hit,
            "wall_error_mm": dict(self._wall_error_mm),
            "target_ras": list(self._target_ras),
            "snapped_target_ras": list(self._snapped_target_ras),
            "target_snap_distance_mm": self._target_snap_distance_mm,
            "entry_source": self._entry_source,
            "entry_ras": list(self._entry_ras),
            "wire_start_ras": list(self._wire_start_ras),
            "guide_mode": self._guide_mode,
            "guide_radius_mm": self._guide_radius_mm,
            "wire_requested": self._wire_requested,
            "wire_resolved": str(env.wire),
            "device_radius_mm": round(float(env.device_radius_mm), 4),
            "wire_nodes": self._wire_nodes,
            "max_steps": self._max_steps,
            "route_length_mm": round(float(env.L), 3),
            "route_polyline_ras": [list(pt) for pt in self._route_polyline_ras],
            "done": bool(sess.done),
            "reached": reached,
            "diverged": diverged,
            "ended_by": str(outcome["ended_by"]) if sess.done else None,
            "claimed_reached": outcome.get("claimed") if sess.done else None,
            "false_claim": bool(outcome.get("false_claim", False)) if sess.done else False,
            "step": int(env.steps),
            "command_count": self._command_count,
            "wire_fed_mm": wire_fed,
            "left_mm": self._last_left_mm,
            "progress": progress,
            "overlap_mm": self._last_overlap_mm,
            "max_overlap_mm": max_overlap,
            "wall_n": self._last_wall_n,
            "peak_wall_force_n": peak_wall,
            "bend_r_mm": self._last_bend_r_mm,
            "tightest_bend_mm": self._tightest_bend_mm,
            "hub_deg": self._last_hub_deg,
            "tip_deg": self._last_tip_deg,
            "torque_lag_deg": self._last_torque_lag_deg,
            "max_torque_lag_deg": self._max_torque_lag_deg,
            "off_route": self._last_off_route,
            "nodes_ras": nodes_ras,
            "tip_ras": list(nodes_ras[-1]),
            "view": {
                "lao_deg": lao_r,
                "cra_deg": cra_r,
                "field_mm": field_r,
                "angle_label": angle_label(lao_r, cra_r),
            },
            "fluoro_png_base64": fluoro_b64,
            "last_message": self._last_message[:256],
            "physics_disclosure": list(PHYSICS_DISCLOSURE),
        }
