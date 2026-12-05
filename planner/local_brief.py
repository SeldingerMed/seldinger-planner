"""Coherent local scalar brief, separate from model-tool and pixel interfaces."""

import hashlib
import json
import re

from fastapi import HTTPException
from fastapi.responses import JSONResponse

from planner.advanced_context import project_territory_context, render_territory_context
from planner.fusion_brief import project_fusion, render_fusion
from planner.numerical_projection import NUMERICAL_KINDS, project_numerical
from planner.planning_context import IDENTITY_KEYS, freeze
from planner.reformat_scene import VERSION, digest, summarize, validate_scene

PLAN_ID = re.compile(r"[A-Za-z0-9_-]{16,128}")

MODES = ("tavr", "coronary_pci", "aortic_peripheral")


def project_scene(identity, envelope):
    if any(envelope[k] != identity[k] for k in IDENTITY_KEYS):
        raise ValueError("Scene identity contradicts brief")
    revision = envelope["scene_revision"]
    if type(revision) is not int or not 0 <= revision <= 1_000_000_000:
        raise ValueError("Invalid scene revision")
    current = envelope["current"]
    status = current["status"]
    if status == "not_confirmed":
        if revision != 0 or envelope["secondary_metadata"] is not None:
            raise ValueError("Contradictory absent scene")
        return {"status": status, "scene_revision": revision}
    scene_id = current["scene_id"]
    if (
        not isinstance(scene_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{16,128}", scene_id) is None
        or revision < 1
    ):
        raise ValueError("Invalid scene identifier")
    if status == "stale":
        if (
            current["inputs"] is not None
            or current["result"] is not None
            or envelope["secondary_metadata"] is not None
        ):
            raise ValueError("Stale scene carries values")
        return {"status": status, "scene_revision": revision, "scene_id": scene_id}
    if status != "current" or current["dependencies"] != {**identity, "version": VERSION}:
        raise ValueError("Contradictory current scene")
    inputs = validate_scene(current["inputs"])
    result = summarize(inputs)
    if result != current["result"] or digest(inputs) != current["input_sha256"]:
        raise ValueError("Scene integrity failed")
    secondary = inputs["secondary"]
    metadata = envelope["secondary_metadata"]
    if secondary is None:
        if metadata is not None:
            raise ValueError("Unexpected secondary source")
        secondary_projection = None
    else:
        if not isinstance(metadata, dict) or any(
            metadata[k] != secondary[k] for k in ("source_id", "image_sha256", "reference_revision")
        ):
            raise ValueError("Secondary identity differs")
        secondary_projection = {
            k: secondary[k] for k in ("source_id", "image_sha256", "reference_revision")
        }
    return {
        "status": status,
        "scene_revision": revision,
        "scene_id": scene_id,
        "input_sha256": current["input_sha256"],
        **result,
        "secondary": secondary_projection,
    }


def project_projection_plan(identity, envelope) -> dict:
    """Scalar-only projection of confirmed C-arm views: no isocenter or path arrays."""
    from planner.carm_geometry import angle_label
    from planner.projection_plan import VERSION as PLAN_VERSION
    from planner.projection_plan import summarize as summarize_plan
    from planner.projection_plan import validate_plan

    if envelope is None:
        return {"status": "unavailable"}
    if not isinstance(envelope, dict) or set(envelope) != {
        *IDENTITY_KEYS,
        "plan_revision",
        "current",
    }:
        raise ValueError("Invalid projection-plan envelope")
    if any(envelope[k] != identity[k] for k in IDENTITY_KEYS):
        raise ValueError("Projection plan identity contradicts brief")
    revision = envelope["plan_revision"]
    if type(revision) is not int or not 0 <= revision <= 1_000_000_000:
        raise ValueError("Invalid projection-plan revision")
    current = envelope["current"]
    status = current["status"]
    if status == "not_confirmed":
        if revision != 0 or current != {"status": "not_confirmed"}:
            raise ValueError("Contradictory absent projection plan")
        return {"status": status, "plan_revision": revision}
    plan_id = current["plan_id"]
    if not isinstance(plan_id, str) or PLAN_ID.fullmatch(plan_id) is None or revision < 1:
        raise ValueError("Invalid projection-plan identifier")
    if status == "stale":
        if current != {"status": "stale", "plan_id": plan_id, "inputs": None, "result": None}:
            raise ValueError("Stale projection plan carries values")
        return {"status": status, "plan_revision": revision, "plan_id": plan_id}
    if (
        status != "current"
        or set(current) != {"status", "plan_id", "dependencies", "input_sha256", "inputs", "result"}
        or current["dependencies"] != {**identity, "version": PLAN_VERSION}
    ):
        raise ValueError("Contradictory current projection plan")
    inputs = validate_plan(current["inputs"])
    result = summarize_plan(inputs)
    if result != current["result"] or digest(inputs) != current["input_sha256"]:
        raise ValueError("Projection plan integrity failed")
    return {
        "status": status,
        "plan_revision": revision,
        "plan_id": plan_id,
        "input_sha256": current["input_sha256"],
        **{key: value for key, value in result.items() if key != "views"},
        "views": [
            {"angle_label": angle_label(view["primary_deg"], view["secondary_deg"]), **view}
            for view in result["views"]
        ],
    }


def render_projection_plan(plan) -> list[str]:
    from planner.carm_geometry import fixed

    lines = ["## C-arm working views", "", f"- Status: {plan['status']}"]
    for field in ("plan_revision", "plan_id", "input_sha256", "convention"):
        if field in plan:
            lines.append(f"- {field}: `{plan[field]}`")
    if plan["status"] != "current":
        return [*lines, "", "No current confirmed C-arm views are included.", ""]
    lines += [
        f"- Target path: {plan['target_point_count']} points, {fixed(plan['target_length_mm'], 2)} mm",
        f"- Foreshortening method: {plan['foreshortening_method'].replace('_', ' ')}",
        "",
        (
            "Operator-confirmed planning geometry derived from the cross-sectional source."
            " The angle convention is declared, not verified against an angiography system,"
            " and no view is registered to an acquired angiogram."
        ),
        "",
    ]
    for view in plan["views"]:
        lines += [
            f"### `{view['name']}`",
            "",
            (
                f"- Angles: {view['angle_label']} (primary {fixed(view['primary_deg'], 1)},"
                f" secondary {fixed(view['secondary_deg'], 1)} degrees)"
            ),
            f"- Source to detector (mm): {fixed(view['source_detector_mm'], 1)}",
            f"- Source to isocenter (mm): {fixed(view['source_isocenter_mm'], 1)}",
            f"- Detector (mm): {fixed(view['detector_width_mm'], 1)} x {fixed(view['detector_height_mm'], 1)}",
            f"- Magnification at isocenter: {fixed(view['magnification_at_isocenter'], 3)}",
            f"- Target foreshortening (%): {fixed(view['foreshortening_percent'], 1)}",
            f"- Target inside detector field: {'yes' if view['target_in_field'] else 'no'}",
            "",
        ]
    return lines


def project_scenarios(identity, envelope, geometry) -> dict:
    """Scalar-only projection of an immutable, current-source alternative set."""
    from planner.device_scenarios import _encoded, validate_identity, validate_scenarios

    if envelope is None:
        return {"status": "unavailable"}
    keys = {
        "case_id",
        "image_sha256",
        "artifact_version",
        "reference_revision",
        "geometry_result_id",
        "catalog_version",
    }
    if not isinstance(envelope, dict) or set(envelope) != keys | {"scenario_revision", "current"}:
        raise ValueError("Invalid saved-alternative envelope")
    binding = validate_identity({key: envelope[key] for key in keys})
    if any(binding[key] != identity[key] for key in IDENTITY_KEYS):
        raise ValueError("Saved alternatives contradict brief identity")
    if geometry is None or binding["geometry_result_id"] != geometry["result_id"]:
        raise ValueError("Saved alternatives contradict current geometry")
    revision = envelope["scenario_revision"]
    if type(revision) is not int or not 0 <= revision <= 9223372036854775806:
        raise ValueError("Invalid saved-alternative revision")
    current = envelope["current"]
    status = current["status"]
    base = {**binding, "scenario_revision": revision, "status": status}
    if status == "not_computed":
        if revision != 0 or current != {"status": "not_computed"}:
            raise ValueError("Contradictory absent alternatives")
        return base
    set_id = current["set_id"]
    if (
        not isinstance(set_id, str)
        or re.fullmatch(r"[A-Za-z0-9_-]{16,128}", set_id) is None
        or revision < 1
    ):
        raise ValueError("Invalid saved-alternative identifier")
    base["set_id"] = set_id
    if status == "stale":
        reasons = current["stale_reasons"]
        if (
            set(current) != {"status", "set_id", "scenarios", "stale_reasons"}
            or current["scenarios"] is not None
            or reasons
            not in (
                ["device_scenario_identity_changed"],
                ["device_scenario_dependencies_changed"],
            )
        ):
            raise ValueError("Contradictory stale alternatives")
        return {**base, "stale_reasons": reasons}
    if status != "current" or set(current) != {
        "status",
        "set_id",
        "dependencies",
        "scenarios_sha256",
        "scenarios",
    }:
        raise ValueError("Unknown saved-alternative state")
    dependencies = current["dependencies"]
    dependency_keys = {
        "case_id",
        "image_sha256",
        "artifact_version",
        "source_revision",
        "operator_sha256",
        "masks",
        "calculation_version",
    }
    if not isinstance(dependencies, dict) or set(dependencies) != dependency_keys:
        raise ValueError("Invalid saved-alternative dependency fields")
    from planner.geometry_contract import CALCULATION_VERSION

    if (
        dependencies["calculation_version"] != CALCULATION_VERSION
        or not isinstance(dependencies["operator_sha256"], str)
        or re.fullmatch(r"[a-f0-9]{64}", dependencies["operator_sha256"]) is None
    ):
        raise ValueError("Invalid saved-alternative calculation identity")
    masks = dependencies["masks"]
    if not isinstance(masks, dict) or set(masks) != {"vessel", "aneurysm"}:
        raise ValueError("Invalid saved-alternative mask roles")
    for mask in masks.values():
        if not isinstance(mask, dict) or set(mask) != {
            "candidate_id",
            "mask_sha256",
            "segmentation_revision",
        }:
            raise ValueError("Invalid saved-alternative mask fields")
        if (
            not isinstance(mask["candidate_id"], str)
            or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", mask["candidate_id"]) is None
            or not isinstance(mask["mask_sha256"], str)
            or re.fullmatch(r"[a-f0-9]{64}", mask["mask_sha256"]) is None
            or type(mask["segmentation_revision"]) is not int
            or not 1 <= mask["segmentation_revision"] <= 9223372036854775807
        ):
            raise ValueError("Invalid saved-alternative mask identity")
    expected = {key: identity[key] for key in ("case_id", "image_sha256", "artifact_version")}
    expected["source_revision"] = identity["reference_revision"]
    if any(dependencies[key] != value for key, value in expected.items()):
        raise ValueError("Saved-alternative dependencies contradict source")
    rows = validate_scenarios(current["scenarios"])
    if hashlib.sha256(_encoded(rows).encode()).hexdigest() != current["scenarios_sha256"]:
        raise ValueError("Saved-alternative content hash differs")
    parameters = (
        "deviceId",
        "diameter",
        "length",
        "height",
        "offset",
        "roll",
        "coilLength",
        "braidAngle",
    )
    return {
        **base,
        "dependencies": dependencies,
        "scenarios_sha256": current["scenarios_sha256"],
        "scenarios": [
            {
                "id": row["id"],
                "name": row["name"],
                "placement": {
                    key: row["placement"][key] for key in parameters if key in row["placement"]
                },
                "path_point_count": len(row["placement"]["path"]),
            }
            for row in rows
        ],
    }


def project_lumen_routes(identity, envelope) -> dict:
    """Scalar-only projection of saved Lumen access routes: no polylines or coordinates."""
    from planner.lumen_contract import LUMEN_ALGORITHM_VERSION, LUMEN_METHOD, encoded

    if envelope is None:
        return {"status": "unavailable"}
    if not isinstance(envelope, dict) or set(envelope) != {
        *IDENTITY_KEYS,
        "kind",
        "current",
    }:
        raise ValueError("Invalid Lumen access-routes envelope")
    if envelope["kind"] != "lumen-access-routes" or any(
        envelope[k] != identity[k] for k in IDENTITY_KEYS
    ):
        raise ValueError("Lumen access-routes identity contradicts brief")
    current = envelope["current"]
    status = current["status"]
    if status == "not_computed":
        if current != {"status": "not_computed", "result": None}:
            raise ValueError("Contradictory absent Lumen access routes")
        return {"status": status}
    result_id = current["result_id"]
    if not isinstance(result_id, str) or PLAN_ID.fullmatch(result_id) is None:
        raise ValueError("Invalid Lumen access-routes identifier")
    if status == "stale":
        if current != {"status": "stale", "result_id": result_id, "result": None}:
            raise ValueError("Stale Lumen access routes carry values")
        return {"status": status, "result_id": result_id}
    if status != "current" or set(current) != {
        "status",
        "result_id",
        "dependencies",
        "parameters",
        "parameters_sha256",
        "result",
    }:
        raise ValueError("Unknown Lumen access-routes state")
    deps = current["dependencies"]
    expected_deps = {
        "case_id": identity["case_id"],
        "image_sha256": identity["image_sha256"],
        "artifact_version": identity["artifact_version"],
        "source_revision": identity["reference_revision"],
        "algorithm_version": LUMEN_ALGORITHM_VERSION,
    }
    if (
        not isinstance(deps, dict)
        or set(deps) != set(expected_deps) | {"masks"}
        or any(deps.get(k) != v for k, v in expected_deps.items())
    ):
        raise ValueError("Lumen access-routes dependencies contradict brief")
    masks = deps["masks"]
    if not isinstance(masks, dict) or set(masks) != {"vessel"}:
        raise ValueError("Invalid Lumen access-routes mask roles")
    vessel_mask = masks["vessel"]
    if (
        not isinstance(vessel_mask, dict)
        or set(vessel_mask) != {"candidate_id", "mask_sha256", "segmentation_revision"}
        or not isinstance(vessel_mask["candidate_id"], str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", vessel_mask["candidate_id"]) is None
        or not isinstance(vessel_mask["mask_sha256"], str)
        or re.fullmatch(r"[a-f0-9]{64}", vessel_mask["mask_sha256"]) is None
        or type(vessel_mask["segmentation_revision"]) is not int
        or not 1 <= vessel_mask["segmentation_revision"] <= 9223372036854775807
    ):
        raise ValueError("Invalid Lumen access-routes vessel mask identity")
    if (
        hashlib.sha256(encoded(current["parameters"]).encode()).hexdigest()
        != current["parameters_sha256"]
    ):
        raise ValueError("Lumen access-routes parameter hash differs")
    result = current["result"]
    if (
        result["method"] != LUMEN_METHOD
        or result["clinical_validation"] is not False
        or result["device_calibrated"] is not False
        or result["operator_confirmation_required"] is not True
        or result["spatial_units"] != "mm"
        or result["coordinate_system"] != "RAS"
    ):
        raise ValueError("Lumen access-routes provenance flags failed")
    return {
        "status": "current",
        "result_id": result_id,
        "parameters_sha256": current["parameters_sha256"],
        "method": result["method"],
        "lumen_commit": result["lumen_commit"],
        "clinical_validation": False,
        "device_calibrated": False,
        "operator_confirmation_required": True,
        "target_snap_distance_mm": result["target_snap_distance_mm"],
        "wall_error_mm": result["wall_error_mm"],
        "tree_node_count": result["tree_summary"]["node_count"],
        "tree_edge_count": result["tree_summary"]["edge_count"],
        "tree_total_length_mm": result["tree_summary"]["total_length_mm"],
        "route_count": len(result["routes"]),
        "routes": [
            {
                "rank": route["rank"],
                "entry_source": route["entry_source"],
                "length_mm": route["length_mm"],
                "tortuosity_index": route["tortuosity_index"],
                "min_lumen_diameter_mm": route["min_lumen_diameter_mm"],
                "median_lumen_diameter_mm": route["median_lumen_diameter_mm"],
                "tightest_bend_radius_mm": route["tightest_bend_radius_mm"],
                "junction_count": route["junction_count"],
                "worst_junction_angle_deg": route["worst_junction_angle_deg"],
                "guide_parking_mode": route["guide_parking"]["mode"],
                "guide_radius_mm": route["guide_parking"]["guide_radius_mm"],
                "guide_park_distance_from_entry_mm": route["guide_parking"][
                    "distance_from_entry_mm"
                ],
                "distal_micro_travel_mm": route["guide_parking"]["distal_micro_travel_mm"],
                "working_view_focus": route["working_view"]["focus_kind"],
                "working_view_angle_label": route["working_view"]["angle_label"],
                "working_view_foreshortening_percent": route["working_view"][
                    "foreshortening_percent"
                ],
                "score": route["score"],
            }
            for route in result["routes"]
        ],
    }


def render_lumen_routes(lumen_summary) -> list[str]:
    from planner.carm_geometry import fixed

    lines = ["## Lumen vascular-tree access routes", "", f"- Status: {lumen_summary['status']}"]
    for field in ("result_id", "parameters_sha256", "lumen_commit"):
        if field in lumen_summary:
            lines.append(f"- {field}: `{lumen_summary[field]}`")
    if lumen_summary["status"] != "current":
        return [*lines, "", "No current Lumen access-route summary is included.", ""]
    wall = lumen_summary["wall_error_mm"]
    lines += [
        (
            f"- Extracted vessel tree: {lumen_summary['tree_edge_count']} edges, "
            f"{fixed(lumen_summary['tree_total_length_mm'], 1)} mm total length"
        ),
        f"- Wall fit error (median / p95 mm): {fixed(wall['median_mm'], 2)} / {fixed(wall['p95_mm'], 2)}",
        f"- Target snap distance (mm): {fixed(lumen_summary['target_snap_distance_mm'], 2)}",
        "",
        (
            "Geometric access diagnostics derived from the accepted vessel mask."
            " Not clinically validated vessel measurements, calibrated device compatibility,"
            " or treatment recommendations."
        ),
        "",
    ]
    for route in lumen_summary["routes"]:
        bend = (
            f"{fixed(route['tightest_bend_radius_mm'], 1)} mm"
            if route["tightest_bend_radius_mm"] is not None
            else "straight"
        )
        junc = (
            f"{fixed(route['worst_junction_angle_deg'], 1)} deg ({route['junction_count']} junctions)"
            if route["worst_junction_angle_deg"] is not None
            else "none"
        )
        lines += [
            f"### Route #{route['rank']} (score {fixed(route['score'], 2)})",
            "",
            f"- Entry mode: {route['entry_source']}",
            f"- Length / tortuosity: {fixed(route['length_mm'], 1)} mm / {fixed(route['tortuosity_index'], 2)}",
            f"- Lumen diameter (min / median mm): {fixed(route['min_lumen_diameter_mm'], 2)} / {fixed(route['median_lumen_diameter_mm'], 2)}",
            f"- Tightest bend radius: {bend}",
            f"- Worst junction angle: {junc}",
            f"- Guide park / distal travel (mm): {fixed(route['guide_park_distance_from_entry_mm'], 1)} / {fixed(route['distal_micro_travel_mm'], 1)}",
            f"- Suggested working view ({route['working_view_focus']}): {route['working_view_angle_label']} (foreshortening {fixed(route['working_view_foreshortening_percent'], 1)}%)",
            "",
        ]
    return lines


def project_lumen_nav_replay(identity, envelope) -> dict:
    """Scalar-only projection of saved Lumen Phase 2 navigation replay: no frames or coordinates."""
    from planner.lumen_contract import LUMEN_SOURCE_COMMIT, encoded
    from planner.lumen_replay_contract import (
        LUMEN_REPLAY_ALGORITHM_VERSION,
        LUMEN_REPLAY_METHOD,
        NEWTON_SOURCE_COMMIT,
        PHYSICS_DISCLOSURE,
        WARP_VERSION,
    )

    if envelope is None:
        return {"status": "unavailable"}
    if not isinstance(envelope, dict) or set(envelope) != {
        *IDENTITY_KEYS,
        "kind",
        "current",
    }:
        raise ValueError("Invalid Lumen navigation replay envelope")
    if envelope["kind"] != "lumen-nav-replay" or any(
        envelope[k] != identity[k] for k in IDENTITY_KEYS
    ):
        raise ValueError("Lumen navigation replay identity contradicts brief")
    current = envelope["current"]
    status = current["status"]
    if status == "not_computed":
        if current != {"status": "not_computed", "result": None}:
            raise ValueError("Contradictory absent Lumen navigation replay")
        return {"status": status}
    result_id = current["result_id"]
    if not isinstance(result_id, str) or PLAN_ID.fullmatch(result_id) is None:
        raise ValueError("Invalid Lumen navigation replay identifier")
    if status == "stale":
        if current != {"status": "stale", "result_id": result_id, "result": None}:
            raise ValueError("Stale Lumen navigation replay carries values")
        return {"status": status, "result_id": result_id}
    if status != "current" or set(current) != {
        "status",
        "result_id",
        "dependencies",
        "parameters",
        "parameters_sha256",
        "result",
    }:
        raise ValueError("Unknown Lumen navigation replay state")
    deps = current["dependencies"]
    expected_deps = {
        "case_id": identity["case_id"],
        "image_sha256": identity["image_sha256"],
        "artifact_version": identity["artifact_version"],
        "source_revision": identity["reference_revision"],
        "algorithm_version": LUMEN_REPLAY_ALGORITHM_VERSION,
    }
    if (
        not isinstance(deps, dict)
        or set(deps) != set(expected_deps) | {"masks"}
        or any(deps.get(k) != v for k, v in expected_deps.items())
    ):
        raise ValueError("Lumen navigation replay dependencies contradict brief")
    masks = deps["masks"]
    if not isinstance(masks, dict) or set(masks) != {"vessel"}:
        raise ValueError("Invalid Lumen navigation replay mask roles")
    vessel_mask = masks["vessel"]
    if (
        not isinstance(vessel_mask, dict)
        or set(vessel_mask) != {"candidate_id", "mask_sha256", "segmentation_revision"}
        or not isinstance(vessel_mask["candidate_id"], str)
        or re.fullmatch(r"[A-Za-z0-9_-]{1,80}", vessel_mask["candidate_id"]) is None
        or not isinstance(vessel_mask["mask_sha256"], str)
        or re.fullmatch(r"[a-f0-9]{64}", vessel_mask["mask_sha256"]) is None
        or type(vessel_mask["segmentation_revision"]) is not int
        or not 1 <= vessel_mask["segmentation_revision"] <= 9223372036854775807
    ):
        raise ValueError("Invalid Lumen navigation replay vessel mask identity")
    if (
        hashlib.sha256(encoded(current["parameters"]).encode()).hexdigest()
        != current["parameters_sha256"]
    ):
        raise ValueError("Lumen navigation replay parameter hash differs")
    result = current["result"]
    if (
        result["method"] != LUMEN_REPLAY_METHOD
        or result["lumen_commit"] != LUMEN_SOURCE_COMMIT
        or result["newton_commit"] != NEWTON_SOURCE_COMMIT
        or result["warp_version"] != WARP_VERSION
        or result["clinical_validation"] is not False
        or result["device_calibrated"] is not False
        or result["operator_confirmation_required"] is not True
        or result["spatial_units"] != "mm"
        or result["coordinate_system"] != "RAS"
        or result["physics_disclosure"] != list(PHYSICS_DISCLOSURE)
    ):
        raise ValueError("Lumen navigation replay provenance flags failed")
    outcome = result["outcome"]
    hotspots = result["hotspots"]
    return {
        "status": "current",
        "result_id": result_id,
        "parameters_sha256": current["parameters_sha256"],
        "method": result["method"],
        "lumen_commit": result["lumen_commit"],
        "newton_commit": result["newton_commit"],
        "warp_version": result["warp_version"],
        "clinical_validation": False,
        "device_calibrated": False,
        "operator_confirmation_required": True,
        "entry_source": result["entry_source"],
        "guide_mode": result["guide_mode"],
        "guide_radius_mm": result["guide_radius_mm"],
        "wire_requested": result["wire_requested"],
        "wire_resolved": result["wire_resolved"],
        "device_radius_mm": result["device_radius_mm"],
        "wire_nodes": result["wire_nodes"],
        "max_steps": result["max_steps"],
        "route_length_mm": result["route_length_mm"],
        "target_snap_distance_mm": result["target_snap_distance_mm"],
        "wall_error_mm": result["wall_error_mm"],
        "outcome": {
            "reached": outcome["reached"],
            "diverged": outcome["diverged"],
            "steps": outcome["steps"],
            "left_mm": outcome["left_mm"],
            "max_overlap_mm": outcome["max_overlap_mm"],
            "peak_wall_force_n": outcome["peak_wall_force_n"],
            "tightest_bend_mm": outcome["tightest_bend_mm"],
            "off_route_steps": outcome["off_route_steps"],
            "stall_count": outcome["stall_count"],
            "max_torque_lag_deg": outcome["max_torque_lag_deg"],
        },
        "hotspot_summary": {
            "peak_wall_force_step": (
                hotspots["peak_wall_force"]["step"]
                if hotspots["peak_wall_force"] is not None
                else None
            ),
            "tightest_bend_step": (
                hotspots["tightest_bend"]["step"] if hotspots["tightest_bend"] is not None else None
            ),
            "stall_hotspot_count": len(hotspots["stalls"]),
        },
    }


def render_lumen_nav_replay(replay_summary) -> list[str]:
    from planner.carm_geometry import fixed

    lines = ["## Lumen navigation replay", "", f"- Status: {replay_summary['status']}"]
    for field in (
        "result_id",
        "parameters_sha256",
        "lumen_commit",
        "newton_commit",
        "warp_version",
    ):
        if field in replay_summary:
            lines.append(f"- {field}: `{replay_summary[field]}`")
    if replay_summary["status"] != "current":
        return [*lines, "", "No current Lumen navigation replay summary is included.", ""]
    outcome = replay_summary["outcome"]
    bend = (
        f"{fixed(outcome['tightest_bend_mm'], 2)} mm"
        if outcome["tightest_bend_mm"] is not None
        else "straight"
    )
    guide = (
        f"{replay_summary['guide_mode']} ({fixed(replay_summary['guide_radius_mm'], 2)} mm)"
        if replay_summary["guide_radius_mm"] is not None
        else f"{replay_summary['guide_mode']} (none)"
    )
    status_label = (
        "diverged"
        if outcome["diverged"]
        else ("reached target" if outcome["reached"] else "incomplete")
    )
    lines += [
        f"- Outcome: {status_label} in {outcome['steps']} / {replay_summary['max_steps']} steps (remaining {fixed(outcome['left_mm'], 2)} mm)",
        f"- Wire: {replay_summary['wire_resolved']} (requested {replay_summary['wire_requested']}, radius {fixed(replay_summary['device_radius_mm'], 2)} mm, {replay_summary['wire_nodes']} segments)",
        f"- Entry / guide: {replay_summary['entry_source']} / {guide}",
        f"- Route length / target snap (mm): {fixed(replay_summary['route_length_mm'], 1)} / {fixed(replay_summary['target_snap_distance_mm'], 2)}",
        f"- Peak wall force (model N) / max overlap (mm): {fixed(outcome['peak_wall_force_n'], 4)} / {fixed(outcome['max_overlap_mm'], 3)}",
        f"- Tightest bend radius / max torque lag: {bend} / {fixed(outcome['max_torque_lag_deg'], 1)} deg",
        f"- Stalls / off-route steps: {outcome['stall_count']} / {outcome['off_route_steps']}",
        "",
        (
            "Automated distal-30mm quasi-static wire replay on the accepted vessel tree."
            " Model-referenced diagnostics only: not clinically validated injury thresholds,"
            " full-length shaft dynamics, or treatment recommendations."
        ),
        "",
    ]
    return lines


def register_local_brief(
    app,
    read_case,
    read_plan,
    read_territory,
    read_scene,
    read_scenarios=None,
    read_numerical=None,
    read_projection=None,
    read_registration=None,
    read_presence=None,
    read_lumen=None,
    read_lumen_replay=None,
):
    def _read_optional_lumen(reader, case_id):
        if reader is None:
            return None
        for attempt in (0, 1):
            try:
                return freeze(reader(case_id))
            except HTTPException as exc:
                if exc.status_code == 503:
                    return None
                if exc.status_code != 409 or attempt:
                    raise
        return None

    def snapshot(case_id):
        case = freeze(read_case(case_id))
        planning = freeze(read_plan(case_id))
        if case["spatial_units"] != "mm" or not planning["reference_revision"]:
            raise HTTPException(409, "Bound millimeter source required")
        identity = {k: planning[k] for k in IDENTITY_KEYS}
        if any(case[k] != identity[k] for k in ("case_id", "image_sha256", "artifact_version")):
            raise HTTPException(409, "Case changed while preparing brief")
        territories = {mode: freeze(read_territory(case_id, mode)) for mode in MODES}
        scene = freeze(read_scene(case_id))
        projection = freeze(read_projection(case_id)) if read_projection is not None else None
        lumen = _read_optional_lumen(read_lumen, case_id)
        lumen_replay = _read_optional_lumen(read_lumen_replay, case_id)
        # Both or neither: a presence report means nothing without its registration.
        registration = presence = None
        if read_registration is not None and read_presence is not None:
            registration = freeze(read_registration(case_id))
            presence = freeze(read_presence(case_id))
        geometry = planning.get("morphometry_summary")
        # This reader requires current geometry. Without that prerequisite,
        # unavailable means not assessed, not that no saved set exists. Do not
        # call it and turn otherwise valid source-only/territory exports into 409.
        scenarios = (
            freeze(read_scenarios(case_id))
            if read_scenarios is not None and geometry is not None
            else None
        )
        if (
            scenarios is not None
            and geometry is not None
            and scenarios["geometry_result_id"] != geometry["result_id"]
        ):
            raise HTTPException(409, "Geometry changed while preparing alternatives")
        if any(
            any(envelope[k] != identity[k] for k in IDENTITY_KEYS)
            for envelope in [
                *territories.values(),
                scene,
                *(
                    envelope
                    for envelope in (projection, registration, presence, lumen, lumen_replay)
                    if envelope is not None
                ),
            ]
        ):
            raise HTTPException(409, "Source changed while preparing brief")
        return freeze(
            {
                "identity": identity,
                "planning": planning,
                "territories": territories,
                "scene": scene,
                "projection": projection,
                "registration": registration,
                "presence": presence,
                "scenarios": scenarios,
                "lumen": lumen,
                "lumen_replay": lumen_replay,
                "numerical": {
                    kind: freeze(read_numerical(case_id, kind)) for kind in NUMERICAL_KINDS
                }
                if read_numerical is not None
                else None,
            }
        )

    @app.get("/api/cases/{case_id}/local-brief")
    def local_brief(case_id: str):
        try:
            before = snapshot(case_id)
            territory = project_territory_context(before["identity"], before["territories"])
            scene = project_scene(before["identity"], before["scene"])
            projection = project_projection_plan(before["identity"], before["projection"])
            fusion = project_fusion(before["identity"], before["registration"], before["presence"])
            lumen_routes = project_lumen_routes(before["identity"], before["lumen"])
            lumen_nav_replay = project_lumen_nav_replay(before["identity"], before["lumen_replay"])
            alternatives = project_scenarios(
                before["identity"],
                before["scenarios"],
                before["planning"].get("morphometry_summary"),
            )
            numerical = (
                [
                    project_numerical(
                        before["identity"],
                        kind,
                        before["numerical"][kind],
                        before["planning"].get("morphometry_summary"),
                    )
                    for kind in NUMERICAL_KINDS
                ]
                if before["numerical"] is not None
                else None
            )
            if snapshot(case_id) != before:
                raise HTTPException(409, "Brief evidence changed; reload")
            lines = ["# Local planning brief", "", "## Source binding", ""]
            lines += [f"- {key}: `{value}`" for key, value in before["identity"].items()]
            lines += ["", "## Current planning evidence", ""]
            for field, label in (
                ("segmentation_summary", "Accepted segmentations"),
                ("morphometry_summary", "Computed morphometry"),
                ("device_sizing_summary", "Saved device sizing"),
            ):
                evidence = before["planning"][field]
                lines += (
                    [
                        f"### {label}",
                        "",
                        "```json",
                        json.dumps(evidence, indent=2, allow_nan=False),
                        "```",
                        "",
                    ]
                    if evidence
                    else [f"- {label}: unavailable"]
                )
            lines += [render_territory_context(territory), "", "## Reformat scene", ""]
            lines += [
                f"- {key}: {value}"
                for key, value in scene.items()
                if value is not None and key != "secondary"
            ]
            if scene.get("secondary"):
                lines += ["", "### Registered secondary source", ""]
                lines += [f"- {key}: `{value}`" for key, value in scene["secondary"].items()]
            lines += [
                "",
                "Scene geometry is operator-confirmed. Display settings are recorded separately by the local viewer."
                if scene["status"] == "current"
                else "No current confirmed scene is included.",
                "",
            ]
            lines += render_projection_plan(projection)
            lines += render_fusion(fusion)
            lines += render_lumen_routes(lumen_routes)
            lines += render_lumen_nav_replay(lumen_nav_replay)
            lines += ["## Saved device alternatives", "", f"- Status: {alternatives['status']}"]
            for field in (
                "scenario_revision",
                "set_id",
                "geometry_result_id",
                "catalog_version",
                "scenarios_sha256",
            ):
                if field in alternatives:
                    lines.append(f"- {field}: `{alternatives[field]}`")
            if alternatives["status"] == "current":
                lines += [
                    "",
                    "Operator-selected procedural parameters, not verified commercial specifications or fit results.",
                    "",
                ]
                for row in alternatives["scenarios"]:
                    lines += [
                        f"### `{row['id']}`",
                        "",
                        "```json",
                        json.dumps(row, indent=2, allow_nan=False),
                        "```",
                        "",
                    ]
            lines += [
                "",
                "## Numerical runs on this anatomy",
                "",
                "Operator-parameter runs, independent of the saved device alternatives.",
                "Parameter hashes bind all validated operator parameters. Custom rest shapes are represented by point count and hash, not coordinates.",
                "",
            ]
            if numerical is None:
                lines.append("Numerical reader unavailable.")
            else:
                for run in numerical:
                    lines += [
                        f"### {run['kind']}",
                        "",
                        "```json",
                        json.dumps(run, indent=2, allow_nan=False),
                        "```",
                        "",
                    ]
            return JSONResponse(
                {
                    **before["identity"],
                    "planning": before["planning"],
                    "territories": territory["modes"],
                    "scene": scene,
                    "projection_plan": projection,
                    "angiogram_fusion": fusion,
                    "lumen_access_routes": lumen_routes,
                    "lumen_nav_replay": lumen_nav_replay,
                    "device_scenarios": alternatives,
                    "numerical_runs": numerical,
                    "markdown": "\n".join(lines),
                },
                headers={"Cache-Control": "no-store"},
            )
        except HTTPException:
            raise
        except (ValueError, TypeError, KeyError, OSError, OverflowError, RecursionError) as exc:
            raise HTTPException(503, "Local brief evidence is unavailable") from exc
