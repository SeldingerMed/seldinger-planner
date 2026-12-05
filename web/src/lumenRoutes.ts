/** Strictly validated client contract and 3D STL builders for Lumen Phase 1 access routes.
 *
 * Mirrors planner/lumen_contract.py. All coordinates are patient RAS millimeters.
 * Outputs are geometric pre-procedural planning diagnostics, never clinically
 * validated measurements or device recommendations.
 */
import type { SceneMesh } from "./devices/DeviceScene";
import { binarySTL, lineTubes } from "./devices/mesh";
import type { Vec3 } from "./obliqueSlice";
import type { Identity } from "./territoryWorkflow";

export const LUMEN_METHOD = "lumen_vascular_tree_route_ranker_v1";
export const MIN_GUIDE_RADIUS_MM = 0.5;
export const MAX_GUIDE_RADIUS_MM = 15.0;
export const MAX_CANDIDATE_ROUTES = 5;

export type LumenScoreComponents = {
  length_term: number;
  caliber_term: number;
  tortuosity_term: number;
  bend_term: number;
  junction_term: number;
};

export type LumenGuideParking = {
  mode: "auto" | "explicit_mm";
  guide_radius_mm: number | null;
  park_ras: Vec3;
  distance_from_entry_mm: number;
  distal_micro_travel_mm: number;
};

export type LumenWorkingView = {
  focus_kind: "worst_junction" | "tightest_bend" | "target_segment";
  isocenter_ras: Vec3;
  primary_deg: number;
  secondary_deg: number;
  foreshortening_percent: number;
  angle_label: string;
};

export type LumenAccessRoute = {
  rank: number;
  entry_node_id: string;
  entry_ras: Vec3;
  entry_source: "operator" | "auto_caudal";
  edge_ids: string[];
  polyline_ras: Vec3[];
  length_mm: number;
  chord_mm: number;
  tortuosity_index: number;
  min_lumen_diameter_mm: number;
  median_lumen_diameter_mm: number;
  narrowest_point_ras: Vec3;
  tightest_bend_radius_mm: number | null;
  tightest_bend_point_ras: Vec3 | null;
  junction_count: number;
  worst_junction_angle_deg: number | null;
  worst_junction_ras: Vec3 | null;
  guide_parking: LumenGuideParking;
  working_view: LumenWorkingView;
  score: number;
  score_components: LumenScoreComponents;
};

export type LumenTreeEdge = {
  edge_id: string;
  node_a: string;
  node_b: string;
  length_mm: number;
  median_diameter_mm: number;
  polyline_ras: Vec3[];
};

export type LumenTreeSummary = {
  node_count: number;
  edge_count: number;
  total_length_mm: number;
  cache_hit: boolean;
  edges: LumenTreeEdge[];
};

export type LumenWallError = {
  median_mm: number;
  p95_mm: number;
  max_mm: number;
};

export type LumenAccessRoutesResult = {
  job_sha256: string;
  method: typeof LUMEN_METHOD;
  lumen_commit: string;
  clinical_validation: false;
  device_calibrated: false;
  operator_confirmation_required: true;
  spatial_units: "mm";
  coordinate_system: "RAS";
  grid_shape: [number, number, number];
  target_ras: Vec3;
  snapped_target_ras: Vec3;
  target_snap_distance_mm: number;
  wall_error_mm: LumenWallError;
  tree_summary: LumenTreeSummary;
  routes: LumenAccessRoute[];
};

export type LumenAccessRoutesParameters = {
  target_ras: Vec3;
  entry_ras: Vec3 | null;
  guide_radius_mm: number | null;
  max_routes: number;
};

export type LumenAccessRoutesCurrent =
  | { status: "not_computed"; result: null }
  | { status: "stale"; result_id: string; result: null }
  | {
      status: "current";
      result_id: string;
      parameters: LumenAccessRoutesParameters;
      parameters_sha256: string;
      result: LumenAccessRoutesResult;
    };

export type LumenAccessRoutesEnvelope = Identity & {
  kind: "lumen-access-routes";
  current: LumenAccessRoutesCurrent;
};

export type LumenRouteHandoff = {
  identityKey: string;
  routeRank: number;
  path: Vec3[];
  isocenter: Vec3;
  primaryDeg: number;
  secondaryDeg: number;
  angleLabel: string;
  focusKind: LumenWorkingView["focus_kind"];
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

const hex64 = (value: unknown): value is string =>
  typeof value === "string" && /^[a-f0-9]{64}$/.test(value);

function parseVec3(value: unknown, label: string): Vec3 {
  if (
    !Array.isArray(value) ||
    value.length !== 3 ||
    !value.every((v) => finite(v) && Math.abs(v) <= 1e6)
  )
    throw new Error(`Invalid ${label}`);
  return [value[0], value[1], value[2]];
}

function parsePolyline(value: unknown, maxPoints: number, label: string): Vec3[] {
  if (!Array.isArray(value) || value.length < 2 || value.length > maxPoints)
    throw new Error(`Invalid ${label}`);
  return value.map((pt) => parseVec3(pt, label));
}

function parseRoute(raw: unknown, expectedRank: number): LumenAccessRoute {
  if (!isRecord(raw)) throw new Error("Invalid route entry");
  if (raw.rank !== expectedRank) throw new Error("Invalid route rank");
  if (typeof raw.entry_node_id !== "string" || !raw.entry_node_id)
    throw new Error("Invalid entry_node_id");
  if (raw.entry_source !== "operator" && raw.entry_source !== "auto_caudal")
    throw new Error("Invalid entry_source");
  if (
    !Array.isArray(raw.edge_ids) ||
    raw.edge_ids.length < 1 ||
    !raw.edge_ids.every((id) => typeof id === "string" && id.length > 0)
  )
    throw new Error("Invalid route edge_ids");
  if (
    !finite(raw.length_mm) ||
    raw.length_mm <= 0 ||
    !finite(raw.chord_mm) ||
    raw.chord_mm <= 0 ||
    !finite(raw.tortuosity_index) ||
    raw.tortuosity_index < 1 - 1e-6 ||
    !finite(raw.min_lumen_diameter_mm) ||
    raw.min_lumen_diameter_mm <= 0 ||
    !finite(raw.median_lumen_diameter_mm) ||
    raw.median_lumen_diameter_mm < raw.min_lumen_diameter_mm - 1e-9
  )
    throw new Error("Invalid route geometry metrics");

  const bendR =
    raw.tightest_bend_radius_mm === null
      ? null
      : finite(raw.tightest_bend_radius_mm) && raw.tightest_bend_radius_mm > 0
        ? raw.tightest_bend_radius_mm
        : (() => {
            throw new Error("Invalid tightest_bend_radius_mm");
          })();
  const bendPt =
    raw.tightest_bend_point_ras === null
      ? null
      : parseVec3(raw.tightest_bend_point_ras, "tightest_bend_point_ras");
  if ((bendR === null) !== (bendPt === null))
    throw new Error("Unpaired tightest bend fields");

  if (
    typeof raw.junction_count !== "number" ||
    !Number.isInteger(raw.junction_count) ||
    raw.junction_count < 0
  )
    throw new Error("Invalid junction_count");
  const jAngle =
    raw.worst_junction_angle_deg === null
      ? null
      : finite(raw.worst_junction_angle_deg) &&
          raw.worst_junction_angle_deg >= 0 &&
          raw.worst_junction_angle_deg <= 180
        ? raw.worst_junction_angle_deg
        : (() => {
            throw new Error("Invalid worst_junction_angle_deg");
          })();
  const jPt =
    raw.worst_junction_ras === null
      ? null
      : parseVec3(raw.worst_junction_ras, "worst_junction_ras");
  if (raw.junction_count === 0 && (jAngle !== null || jPt !== null))
    throw new Error("Unexpected junction metrics");
  if (raw.junction_count > 0 && (jAngle === null || jPt === null))
    throw new Error("Missing junction metrics");

  if (!isRecord(raw.guide_parking)) throw new Error("Invalid guide_parking");
  const gp = raw.guide_parking;
  if (gp.mode !== "auto" && gp.mode !== "explicit_mm")
    throw new Error("Invalid guide_parking mode");
  const guideRadius =
    gp.guide_radius_mm === null
      ? null
      : finite(gp.guide_radius_mm) &&
          gp.guide_radius_mm >= MIN_GUIDE_RADIUS_MM &&
          gp.guide_radius_mm <= MAX_GUIDE_RADIUS_MM
        ? gp.guide_radius_mm
        : (() => {
            throw new Error("Invalid guide_radius_mm");
          })();
  if (
    !finite(gp.distance_from_entry_mm) ||
    gp.distance_from_entry_mm < 0 ||
    !finite(gp.distal_micro_travel_mm) ||
    gp.distal_micro_travel_mm < 0
  )
    throw new Error("Invalid guide parking distances");

  if (!isRecord(raw.working_view)) throw new Error("Invalid working_view");
  const wv = raw.working_view;
  if (
    wv.focus_kind !== "worst_junction" &&
    wv.focus_kind !== "tightest_bend" &&
    wv.focus_kind !== "target_segment"
  )
    throw new Error("Invalid working_view focus_kind");
  if (
    !finite(wv.primary_deg) ||
    Math.abs(wv.primary_deg) > 120 ||
    !finite(wv.secondary_deg) ||
    Math.abs(wv.secondary_deg) > 45 ||
    !finite(wv.foreshortening_percent) ||
    wv.foreshortening_percent < 0 ||
    wv.foreshortening_percent > 100 ||
    typeof wv.angle_label !== "string" ||
    !wv.angle_label
  )
    throw new Error("Invalid working_view values");

  if (!finite(raw.score) || raw.score < 0 || !isRecord(raw.score_components))
    throw new Error("Invalid score");
  const sc = raw.score_components;
  const comps: LumenScoreComponents = {
    length_term: finite(sc.length_term) && sc.length_term >= 0 ? sc.length_term : -1,
    caliber_term: finite(sc.caliber_term) && sc.caliber_term >= 0 ? sc.caliber_term : -1,
    tortuosity_term:
      finite(sc.tortuosity_term) && sc.tortuosity_term >= 0 ? sc.tortuosity_term : -1,
    bend_term: finite(sc.bend_term) && sc.bend_term >= 0 ? sc.bend_term : -1,
    junction_term: finite(sc.junction_term) && sc.junction_term >= 0 ? sc.junction_term : -1,
  };
  if (Object.values(comps).some((v) => v < 0))
    throw new Error("Invalid score_components");
  const compSum =
    comps.length_term +
    comps.caliber_term +
    comps.tortuosity_term +
    comps.bend_term +
    comps.junction_term;
  if (Math.abs(raw.score - compSum) > 1e-5)
    throw new Error("Route score disagrees with score_components");
  if (
    Math.abs(
      gp.distance_from_entry_mm + gp.distal_micro_travel_mm - raw.length_mm,
    ) > Math.max(0.5, 0.02 * raw.length_mm)
  )
    throw new Error("Guide parking distances disagree with route length");

  return {
    rank: raw.rank,
    entry_node_id: raw.entry_node_id,
    entry_ras: parseVec3(raw.entry_ras, "entry_ras"),
    entry_source: raw.entry_source,
    edge_ids: [...raw.edge_ids],
    polyline_ras: parsePolyline(raw.polyline_ras, 128, "route polyline"),
    length_mm: raw.length_mm,
    chord_mm: raw.chord_mm,
    tortuosity_index: raw.tortuosity_index,
    min_lumen_diameter_mm: raw.min_lumen_diameter_mm,
    median_lumen_diameter_mm: raw.median_lumen_diameter_mm,
    narrowest_point_ras: parseVec3(raw.narrowest_point_ras, "narrowest_point_ras"),
    tightest_bend_radius_mm: bendR,
    tightest_bend_point_ras: bendPt,
    junction_count: raw.junction_count,
    worst_junction_angle_deg: jAngle,
    worst_junction_ras: jPt,
    guide_parking: {
      mode: gp.mode,
      guide_radius_mm: guideRadius,
      park_ras: parseVec3(gp.park_ras, "guide park"),
      distance_from_entry_mm: gp.distance_from_entry_mm,
      distal_micro_travel_mm: gp.distal_micro_travel_mm,
    },
    working_view: {
      focus_kind: wv.focus_kind,
      isocenter_ras: parseVec3(wv.isocenter_ras, "working_view isocenter"),
      primary_deg: wv.primary_deg,
      secondary_deg: wv.secondary_deg,
      foreshortening_percent: wv.foreshortening_percent,
      angle_label: wv.angle_label,
    },
    score: raw.score,
    score_components: comps,
  };
}

function parseResult(raw: unknown): LumenAccessRoutesResult {
  if (!isRecord(raw)) throw new Error("Invalid Lumen result");
  if (
    !hex64(raw.job_sha256) ||
    raw.method !== LUMEN_METHOD ||
    typeof raw.lumen_commit !== "string" ||
    raw.lumen_commit.length < 7 ||
    raw.clinical_validation !== false ||
    raw.device_calibrated !== false ||
    raw.operator_confirmation_required !== true ||
    raw.spatial_units !== "mm" ||
    raw.coordinate_system !== "RAS"
  )
    throw new Error("Invalid Lumen result provenance");

  if (
    !Array.isArray(raw.grid_shape) ||
    raw.grid_shape.length !== 3 ||
    !raw.grid_shape.every((n) => typeof n === "number" && Number.isInteger(n) && n >= 1)
  )
    throw new Error("Invalid grid_shape");

  if (!finite(raw.target_snap_distance_mm) || raw.target_snap_distance_mm < 0)
    throw new Error("Invalid target_snap_distance_mm");

  if (!isRecord(raw.wall_error_mm)) throw new Error("Invalid wall_error_mm");
  const we = raw.wall_error_mm;
  if (
    !finite(we.median_mm) ||
    we.median_mm < 0 ||
    !finite(we.p95_mm) ||
    we.p95_mm < we.median_mm - 1e-9 ||
    !finite(we.max_mm) ||
    we.max_mm < we.p95_mm - 1e-9
  )
    throw new Error("Invalid wall_error_mm values");

  if (!isRecord(raw.tree_summary)) throw new Error("Invalid tree_summary");
  const ts = raw.tree_summary;
  if (
    typeof ts.node_count !== "number" ||
    !Number.isInteger(ts.node_count) ||
    ts.node_count < 2 ||
    typeof ts.edge_count !== "number" ||
    !Number.isInteger(ts.edge_count) ||
    ts.edge_count < 1 ||
    !finite(ts.total_length_mm) ||
    ts.total_length_mm <= 0 ||
    typeof ts.cache_hit !== "boolean" ||
    !Array.isArray(ts.edges) ||
    ts.edges.length !== ts.edge_count
  )
    throw new Error("Invalid tree_summary fields");
  const edges: LumenTreeEdge[] = ts.edges.map((e) => {
    if (
      !isRecord(e) ||
      typeof e.edge_id !== "string" ||
      !e.edge_id ||
      typeof e.node_a !== "string" ||
      !e.node_a ||
      typeof e.node_b !== "string" ||
      !e.node_b ||
      !finite(e.length_mm) ||
      e.length_mm <= 0 ||
      !finite(e.median_diameter_mm) ||
      e.median_diameter_mm <= 0
    )
      throw new Error("Invalid tree edge");
    return {
      edge_id: e.edge_id,
      node_a: e.node_a,
      node_b: e.node_b,
      length_mm: e.length_mm,
      median_diameter_mm: e.median_diameter_mm,
      polyline_ras: parsePolyline(e.polyline_ras, 32, "tree edge polyline"),
    };
  });

  if (
    !Array.isArray(raw.routes) ||
    raw.routes.length < 1 ||
    raw.routes.length > MAX_CANDIDATE_ROUTES
  )
    throw new Error("Invalid routes list");
  const routes = raw.routes.map((route, i) => parseRoute(route, i + 1));
  for (let i = 1; i < routes.length; i++) {
    if (routes[i].score + 1e-9 < routes[i - 1].score)
      throw new Error("Routes are not sorted by score");
  }

  const targetRas = parseVec3(raw.target_ras, "target_ras");
  const snappedTargetRas = parseVec3(
    raw.snapped_target_ras,
    "snapped_target_ras",
  );
  const snapDist = Math.hypot(
    targetRas[0] - snappedTargetRas[0],
    targetRas[1] - snappedTargetRas[1],
    targetRas[2] - snappedTargetRas[2],
  );
  if (Math.abs(raw.target_snap_distance_mm - snapDist) > 1e-3)
    throw new Error("target_snap_distance_mm disagrees with coordinates");
  const edgeIds = new Set(edges.map((e) => e.edge_id));
  for (const route of routes) {
    if (route.edge_ids.some((eid) => !edgeIds.has(eid)))
      throw new Error("Route references unknown tree edge");
  }

  return {
    job_sha256: raw.job_sha256,
    method: LUMEN_METHOD,
    lumen_commit: raw.lumen_commit,
    clinical_validation: false,
    device_calibrated: false,
    operator_confirmation_required: true,
    spatial_units: "mm",
    coordinate_system: "RAS",
    grid_shape: [raw.grid_shape[0], raw.grid_shape[1], raw.grid_shape[2]],
    target_ras: targetRas,
    snapped_target_ras: snappedTargetRas,
    target_snap_distance_mm: raw.target_snap_distance_mm,
    wall_error_mm: {
      median_mm: we.median_mm,
      p95_mm: we.p95_mm,
      max_mm: we.max_mm,
    },
    tree_summary: {
      node_count: ts.node_count,
      edge_count: ts.edge_count,
      total_length_mm: ts.total_length_mm,
      cache_hit: ts.cache_hit,
      edges,
    },
    routes,
  };
}

export function parseLumenAccessRoutes(
  raw: unknown,
  identity: Identity,
): LumenAccessRoutesEnvelope {
  if (!isRecord(raw) || raw.kind !== "lumen-access-routes")
    throw new Error("Invalid Lumen access-routes envelope");
  if (
    raw.case_id !== identity.case_id ||
    raw.image_sha256 !== identity.image_sha256 ||
    raw.artifact_version !== identity.artifact_version ||
    raw.reference_revision !== identity.reference_revision
  )
    throw new Error("Lumen access-routes identity mismatch");
  if (!isRecord(raw.current)) throw new Error("Missing current status");
  const cur = raw.current;
  if (cur.status === "not_computed") {
    return {
      ...identity,
      kind: "lumen-access-routes",
      current: { status: "not_computed", result: null },
    };
  }
  if (cur.status === "stale") {
    if (typeof cur.result_id !== "string" || !cur.result_id)
      throw new Error("Missing stale result_id");
    return {
      ...identity,
      kind: "lumen-access-routes",
      current: { status: "stale", result_id: cur.result_id, result: null },
    };
  }
  if (cur.status !== "current") throw new Error("Unknown Lumen route status");
  if (
    typeof cur.result_id !== "string" ||
    !cur.result_id ||
    !hex64(cur.parameters_sha256) ||
    !isRecord(cur.parameters)
  )
    throw new Error("Invalid current Lumen route metadata");
  const p = cur.parameters;
  const parsedParams: LumenAccessRoutesParameters = {
    target_ras: parseVec3(p.target_ras, "parameters.target_ras"),
    entry_ras:
      p.entry_ras === null ? null : parseVec3(p.entry_ras, "parameters.entry_ras"),
    guide_radius_mm:
      p.guide_radius_mm === null
        ? null
        : finite(p.guide_radius_mm)
          ? p.guide_radius_mm
          : (() => {
              throw new Error("Invalid parameters.guide_radius_mm");
            })(),
    max_routes:
      typeof p.max_routes === "number" &&
      Number.isInteger(p.max_routes) &&
      p.max_routes >= 1 &&
      p.max_routes <= MAX_CANDIDATE_ROUTES
        ? p.max_routes
        : (() => {
            throw new Error("Invalid parameters.max_routes");
          })(),
  };
  return {
    ...identity,
    kind: "lumen-access-routes",
    current: {
      status: "current",
      result_id: cur.result_id,
      parameters: parsedParams,
      parameters_sha256: cur.parameters_sha256,
      result: parseResult(cur.result),
    },
  };
}

/** Convert Lumen ranked route and/or vascular tree edges to NiiVue binary STL tube meshes. */
export function buildLumenRouteMeshes(
  result: LumenAccessRoutesResult,
  selectedRank: number,
  options: { showRoute: boolean; showTree: boolean },
): SceneMesh[] {
  const meshes: SceneMesh[] = [];
  if (options.showTree) {
    const lines = result.tree_summary.edges
      .map((edge) => edge.polyline_ras)
      .filter((line) => line.length >= 2)
      .slice(0, 512);
    if (lines.length > 0) {
      try {
        meshes.push({
          id: "lumen-vessel-tree",
          buffer: binarySTL(lineTubes(lines, 0.14, 5)),
          color: [110, 224, 245, 255],
          opacity: 0.5,
        });
      } catch {
        /* Degenerate tree polylines are skipped rather than crashing 3D display. */
      }
    }
  }
  if (options.showRoute) {
    const route =
      result.routes.find((item) => item.rank === selectedRank) ?? result.routes[0];
    if (route && route.polyline_ras.length >= 2) {
      try {
        meshes.push({
          id: "lumen-access-route",
          buffer: binarySTL(lineTubes([route.polyline_ras], 0.35, 6)),
          color: [255, 184, 56, 255],
          opacity: 0.95,
        });
      } catch {
        /* Degenerate route polylines are skipped rather than crashing 3D display. */
      }
    }
  }
  return meshes;
}

export function buildCArmHandoff(
  route: LumenAccessRoute,
  identityKey: string,
): LumenRouteHandoff {
  return {
    identityKey,
    routeRank: route.rank,
    path: route.polyline_ras.map((pt) => [...pt] as Vec3),
    isocenter: [...route.working_view.isocenter_ras] as Vec3,
    primaryDeg: route.working_view.primary_deg,
    secondaryDeg: route.working_view.secondary_deg,
    angleLabel: route.working_view.angle_label,
    focusKind: route.working_view.focus_kind,
  };
}
