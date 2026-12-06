/** Strictly validated client contract for Lumen Phase 3 interactive navigation sessions.
 *
 * Mirrors planner/lumen_session_contract.py and planner/lumen_session_server.py.
 * All coordinates are patient RAS millimeters. Outputs are non-clinical,
 * uncalibrated distal-wire simulation diagnostics.
 */
import { angleLabel } from "./carmGeometry";
import {
  LUMEN_SOURCE_COMMIT,
  MAX_ENTRY_SNAP_MM,
  MAX_GUIDE_RADIUS_MM,
  MAX_TARGET_SNAP_MM,
  MAX_WIRE_NODES,
  MIN_GUIDE_RADIUS_MM,
  MIN_WIRE_NODES,
  NEWTON_SOURCE_COMMIT,
  PHYSICS_DISCLOSURE,
  WARP_VERSION,
  WIRE_PRESETS,
  type LumenReplayWallError,
  type LumenResolvedWire,
  type LumenWirePreset,
} from "./lumenReplay";
import type { Vec3 } from "./obliqueSlice";
import type { Identity } from "./territoryWorkflow";

export {
  LUMEN_SOURCE_COMMIT,
  MAX_ENTRY_SNAP_MM,
  MAX_GUIDE_RADIUS_MM,
  MAX_TARGET_SNAP_MM,
  MAX_WIRE_NODES,
  MIN_GUIDE_RADIUS_MM,
  MIN_WIRE_NODES,
  NEWTON_SOURCE_COMMIT,
  PHYSICS_DISCLOSURE,
  WARP_VERSION,
  WIRE_PRESETS,
};
export type { LumenResolvedWire, LumenWirePreset };

export const LUMEN_SESSION_ALGORITHM_VERSION = "lumen-nav-session-v1";
export const LUMEN_SESSION_METHOD = "lumen_treenav_interactive_session_v1";

export const MAX_ADVANCE_MM = 20.0;
export const MAX_ROTATE_DEG = 180.0;
export const MIN_LAO_DEG = -90.0;
export const MAX_LAO_DEG = 90.0;
export const MIN_CRA_DEG = -45.0;
export const MAX_CRA_DEG = 45.0;
export const MIN_FIELD_MM = 20.0;
export const MAX_FIELD_MM = 400.0;

export const MIN_SESSION_MAX_STEPS = 40;
export const MAX_SESSION_MAX_STEPS = 400;
export const DEFAULT_SESSION_MAX_STEPS = 200;
export const MAX_ROUTE_POINTS = 160;
export const MAX_FLUORO_PNG_BYTES = 196608;

const WIRE_RADIUS_MM: Record<LumenResolvedWire, number> = {
  micro: 0.2,
  "0.035": 0.45,
};

const PNG_B64_PREFIX = "iVBORw0KGgo"; // Exact base64 encoding of 8-byte PNG signature \x89PNG\r\n\x1a\n

export type LumenSessionView = {
  lao_deg: number;
  cra_deg: number;
  field_mm: number;
  angle_label: string;
};

export type LumenSessionParameters = {
  target_ras: Vec3;
  entry_ras: Vec3 | null;
  wire: LumenWirePreset;
  guide_radius_mm: number | null;
  max_steps: number;
  initial_lao_deg: number;
  initial_cra_deg: number;
};

export type LumenSessionSnapshot = {
  job_sha256: string;
  method: typeof LUMEN_SESSION_METHOD;
  lumen_commit: string;
  newton_commit: string;
  warp_version: string;
  clinical_validation: false;
  device_calibrated: false;
  operator_confirmation_required: true;
  spatial_units: "mm";
  coordinate_system: "RAS";
  grid_shape: [number, number, number];
  tree_cache_hit: boolean;
  wall_error_mm: LumenReplayWallError;
  target_ras: Vec3;
  snapped_target_ras: Vec3;
  target_snap_distance_mm: number;
  entry_source: "operator" | "auto_caudal";
  entry_ras: Vec3;
  wire_start_ras: Vec3;
  guide_mode: "auto" | "explicit_mm";
  guide_radius_mm: number | null;
  wire_requested: LumenWirePreset;
  wire_resolved: LumenResolvedWire;
  device_radius_mm: number;
  wire_nodes: number;
  max_steps: number;
  route_length_mm: number;
  route_polyline_ras: Vec3[];
  done: boolean;
  reached: boolean;
  diverged: boolean;
  ended_by: string | null;
  claimed_reached: boolean | null;
  false_claim: boolean;
  step: number;
  command_count: number;
  wire_fed_mm: number;
  left_mm: number;
  progress: number;
  overlap_mm: number;
  max_overlap_mm: number;
  wall_n: number;
  peak_wall_force_n: number;
  bend_r_mm: number | null;
  tightest_bend_mm: number | null;
  hub_deg: number;
  tip_deg: number;
  torque_lag_deg: number;
  max_torque_lag_deg: number;
  off_route: boolean;
  nodes_ras: Vec3[];
  tip_ras: Vec3;
  view: LumenSessionView;
  fluoro_png_base64: string | null;
  last_message: string;
  physics_disclosure: string[];
};

export type LumenSessionEnvelope = Identity & {
  kind: "lumen-nav-session";
  session_id: string;
  active: boolean;
  parameters: LumenSessionParameters;
  state: LumenSessionSnapshot;
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

const hex64 = (value: unknown): value is string =>
  typeof value === "string" && /^[a-f0-9]{64}$/.test(value);

const sessionIdValid = (value: unknown): value is string =>
  typeof value === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(value);

function assertExactKeys(
  record: Record<string, unknown>,
  expected: readonly string[],
  label: string,
): void {
  const actual = Object.keys(record);
  if (actual.length !== expected.length) {
    throw new Error(`Invalid ${label} fields`);
  }
  const allowed = new Set(expected);
  for (const key of actual) {
    if (!allowed.has(key)) {
      throw new Error(`Invalid ${label} fields`);
    }
  }
}

function dist3(a: Vec3, b: Vec3): number {
  return Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
}

function parseVec3(value: unknown, label: string): Vec3 {
  if (
    !Array.isArray(value) ||
    value.length !== 3 ||
    !value.every((v) => finite(v) && Math.abs(v) <= 1e6)
  ) {
    throw new Error(`Invalid ${label}`);
  }
  return [value[0], value[1], value[2]];
}

function parsePolyline(value: unknown, maxPoints: number, label: string): Vec3[] {
  if (!Array.isArray(value) || value.length < 2 || value.length > maxPoints) {
    throw new Error(`Invalid ${label}`);
  }
  return value.map((pt) => parseVec3(pt, label));
}

function parseView(raw: unknown): LumenSessionView {
  if (!isRecord(raw)) throw new Error("Invalid interactive C-arm view");
  assertExactKeys(
    raw,
    ["lao_deg", "cra_deg", "field_mm", "angle_label"],
    "interactive C-arm view",
  );
  if (
    !finite(raw.lao_deg) ||
    raw.lao_deg < MIN_LAO_DEG ||
    raw.lao_deg > MAX_LAO_DEG ||
    !finite(raw.cra_deg) ||
    raw.cra_deg < MIN_CRA_DEG ||
    raw.cra_deg > MAX_CRA_DEG ||
    !finite(raw.field_mm) ||
    raw.field_mm < MIN_FIELD_MM ||
    raw.field_mm > MAX_FIELD_MM
  ) {
    throw new Error("Out-of-range interactive C-arm view");
  }
  if (raw.angle_label !== angleLabel(raw.lao_deg, raw.cra_deg)) {
    throw new Error("Interactive C-arm angle_label disagrees with view angles");
  }
  return {
    lao_deg: raw.lao_deg,
    cra_deg: raw.cra_deg,
    field_mm: raw.field_mm,
    angle_label: raw.angle_label,
  };
}

function parseFluoroPngBase64(raw: unknown, required: boolean): string | null {
  if (raw === null) {
    if (required) throw new Error("Missing fluoroscopy PNG frame");
    return null;
  }
  if (
    typeof raw !== "string" ||
    raw.length < 16 ||
    raw.length > MAX_FLUORO_PNG_BYTES * 2 ||
    raw.length % 4 !== 0 ||
    !/^[A-Za-z0-9+/]+={0,2}$/.test(raw) ||
    !raw.startsWith(PNG_B64_PREFIX)
  ) {
    throw new Error("Invalid fluoroscopy PNG base64 payload");
  }
  const pad = raw.endsWith("==") ? 2 : raw.endsWith("=") ? 1 : 0;
  const decodedBytes = (raw.length / 4) * 3 - pad;
  if (decodedBytes <= 8 || decodedBytes > MAX_FLUORO_PNG_BYTES) {
    throw new Error("Fluoroscopy PNG byte length out of bounds");
  }
  return raw;
}

function parseParameters(raw: unknown): LumenSessionParameters {
  if (!isRecord(raw)) throw new Error("Invalid interactive session parameters");
  assertExactKeys(
    raw,
    [
      "target_ras",
      "entry_ras",
      "wire",
      "guide_radius_mm",
      "max_steps",
      "initial_lao_deg",
      "initial_cra_deg",
    ],
    "interactive session parameters",
  );
  const target_ras = parseVec3(raw.target_ras, "parameters.target_ras");
  const entry_ras =
    raw.entry_ras === null ? null : parseVec3(raw.entry_ras, "parameters.entry_ras");
  if (
    typeof raw.wire !== "string" ||
    !(WIRE_PRESETS as readonly string[]).includes(raw.wire)
  ) {
    throw new Error("Invalid parameters.wire");
  }
  let guide_radius_mm: number | null = null;
  if (raw.guide_radius_mm !== null) {
    if (
      !finite(raw.guide_radius_mm) ||
      raw.guide_radius_mm < MIN_GUIDE_RADIUS_MM ||
      raw.guide_radius_mm > MAX_GUIDE_RADIUS_MM
    ) {
      throw new Error("Invalid parameters.guide_radius_mm");
    }
    guide_radius_mm = raw.guide_radius_mm;
  }
  if (
    typeof raw.max_steps !== "number" ||
    !Number.isInteger(raw.max_steps) ||
    raw.max_steps < MIN_SESSION_MAX_STEPS ||
    raw.max_steps > MAX_SESSION_MAX_STEPS
  ) {
    throw new Error("Invalid parameters.max_steps");
  }
  if (
    !finite(raw.initial_lao_deg) ||
    raw.initial_lao_deg < MIN_LAO_DEG ||
    raw.initial_lao_deg > MAX_LAO_DEG ||
    !finite(raw.initial_cra_deg) ||
    raw.initial_cra_deg < MIN_CRA_DEG ||
    raw.initial_cra_deg > MAX_CRA_DEG
  ) {
    throw new Error("Invalid initial C-arm angles");
  }
  return {
    target_ras,
    entry_ras,
    wire: raw.wire as LumenWirePreset,
    guide_radius_mm,
    max_steps: raw.max_steps,
    initial_lao_deg: raw.initial_lao_deg,
    initial_cra_deg: raw.initial_cra_deg,
  };
}

function validateDependencies(raw: unknown, expected: Identity): void {
  if (!isRecord(raw)) throw new Error("Invalid interactive session dependencies");
  assertExactKeys(
    raw,
    [
      "case_id",
      "image_sha256",
      "artifact_version",
      "source_revision",
      "algorithm_version",
      "masks",
    ],
    "interactive session dependencies",
  );
  if (
    raw.case_id !== expected.case_id ||
    raw.image_sha256 !== expected.image_sha256 ||
    raw.artifact_version !== expected.artifact_version ||
    raw.source_revision !== expected.reference_revision ||
    raw.algorithm_version !== LUMEN_SESSION_ALGORITHM_VERSION ||
    !isRecord(raw.masks)
  ) {
    throw new Error("Interactive session dependencies do not match case or algorithm");
  }
  assertExactKeys(raw.masks, ["vessel"], "interactive session masks");
  const vessel = raw.masks.vessel;
  if (!isRecord(vessel)) throw new Error("Invalid vessel mask dependency");
  assertExactKeys(
    vessel,
    ["candidate_id", "mask_sha256", "segmentation_revision"],
    "vessel mask dependency",
  );
  if (
    typeof vessel.candidate_id !== "string" ||
    !vessel.candidate_id ||
    !hex64(vessel.mask_sha256) ||
    typeof vessel.segmentation_revision !== "number" ||
    !Number.isInteger(vessel.segmentation_revision) ||
    vessel.segmentation_revision < 1
  ) {
    throw new Error("Invalid vessel mask dependency fields");
  }
}

const SNAPSHOT_KEYS = [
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
] as const;

function parseSnapshot(
  raw: unknown,
  parameters: LumenSessionParameters,
): LumenSessionSnapshot {
  if (!isRecord(raw)) throw new Error("Invalid interactive session snapshot");
  assertExactKeys(raw, SNAPSHOT_KEYS, "interactive session snapshot");

  if (
    !hex64(raw.job_sha256) ||
    raw.method !== LUMEN_SESSION_METHOD ||
    raw.lumen_commit !== LUMEN_SOURCE_COMMIT ||
    raw.newton_commit !== NEWTON_SOURCE_COMMIT ||
    raw.warp_version !== WARP_VERSION ||
    raw.clinical_validation !== false ||
    raw.device_calibrated !== false ||
    raw.operator_confirmation_required !== true ||
    raw.spatial_units !== "mm" ||
    raw.coordinate_system !== "RAS"
  ) {
    throw new Error("Invalid interactive session provenance or validation flags");
  }

  if (
    !Array.isArray(raw.physics_disclosure) ||
    raw.physics_disclosure.length !== PHYSICS_DISCLOSURE.length ||
    !raw.physics_disclosure.every((item, idx) => item === PHYSICS_DISCLOSURE[idx])
  ) {
    throw new Error("Invalid interactive session physics_disclosure");
  }

  if (
    !Array.isArray(raw.grid_shape) ||
    raw.grid_shape.length !== 3 ||
    !raw.grid_shape.every(
      (n) => typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= 2048,
    )
  ) {
    throw new Error("Invalid interactive session grid_shape");
  }
  if (typeof raw.tree_cache_hit !== "boolean") {
    throw new Error("Invalid interactive session tree_cache_hit");
  }

  if (!isRecord(raw.wall_error_mm)) throw new Error("Invalid wall_error_mm");
  assertExactKeys(
    raw.wall_error_mm,
    ["median_mm", "p95_mm", "max_mm"],
    "wall_error_mm",
  );
  if (
    !finite(raw.wall_error_mm.median_mm) ||
    !finite(raw.wall_error_mm.p95_mm) ||
    !finite(raw.wall_error_mm.max_mm) ||
    raw.wall_error_mm.median_mm < 0 ||
    raw.wall_error_mm.p95_mm < raw.wall_error_mm.median_mm ||
    raw.wall_error_mm.max_mm < raw.wall_error_mm.p95_mm
  ) {
    throw new Error("Invalid interactive session wall_error_mm");
  }

  const target_ras = parseVec3(raw.target_ras, "target_ras");
  if (dist3(target_ras, parameters.target_ras) > 1e-3) {
    throw new Error("Snapshot target_ras disagrees with parameters");
  }
  const snapped_target_ras = parseVec3(raw.snapped_target_ras, "snapped_target_ras");
  if (
    !finite(raw.target_snap_distance_mm) ||
    raw.target_snap_distance_mm < 0 ||
    raw.target_snap_distance_mm > MAX_TARGET_SNAP_MM + 1e-3 ||
    Math.abs(raw.target_snap_distance_mm - dist3(target_ras, snapped_target_ras)) > 1e-3
  ) {
    throw new Error("Invalid target_snap_distance_mm");
  }

  const expectedEntrySource = parameters.entry_ras !== null ? "operator" : "auto_caudal";
  if (raw.entry_source !== expectedEntrySource) {
    throw new Error("Snapshot entry_source disagrees with parameters");
  }
  const entry_ras = parseVec3(raw.entry_ras, "entry_ras");
  if (
    parameters.entry_ras !== null &&
    dist3(entry_ras, parameters.entry_ras) > MAX_ENTRY_SNAP_MM + 1e-3
  ) {
    throw new Error("Snapshot entry_ras exceeds snap tolerance");
  }
  const wire_start_ras = parseVec3(raw.wire_start_ras, "wire_start_ras");

  const expectedGuideMode = parameters.guide_radius_mm !== null ? "explicit_mm" : "auto";
  if (raw.guide_mode !== expectedGuideMode) {
    throw new Error("Snapshot guide_mode disagrees with parameters");
  }
  let guide_radius_mm: number | null = null;
  if (raw.guide_radius_mm !== null) {
    if (
      !finite(raw.guide_radius_mm) ||
      raw.guide_radius_mm < MIN_GUIDE_RADIUS_MM ||
      raw.guide_radius_mm > MAX_GUIDE_RADIUS_MM
    ) {
      throw new Error("Invalid snapshot guide_radius_mm");
    }
    if (
      parameters.guide_radius_mm !== null &&
      Math.abs(raw.guide_radius_mm - parameters.guide_radius_mm) > 1e-6
    ) {
      throw new Error("Snapshot guide_radius_mm disagrees with parameters");
    }
    guide_radius_mm = raw.guide_radius_mm;
  } else if (expectedGuideMode === "explicit_mm") {
    throw new Error("explicit_mm guide_mode requires guide_radius_mm");
  }

  if (raw.wire_requested !== parameters.wire) {
    throw new Error("Snapshot wire_requested disagrees with parameters");
  }
  if (raw.wire_resolved !== "micro" && raw.wire_resolved !== "0.035") {
    throw new Error("Invalid snapshot wire_resolved");
  }
  if (parameters.wire !== "auto" && raw.wire_resolved !== parameters.wire) {
    throw new Error("Snapshot wire_resolved disagrees with explicit wire preset");
  }
  if (
    !finite(raw.device_radius_mm) ||
    Math.abs(raw.device_radius_mm - WIRE_RADIUS_MM[raw.wire_resolved]) > 1e-6
  ) {
    throw new Error("Snapshot device_radius_mm disagrees with wire_resolved");
  }

  if (
    typeof raw.wire_nodes !== "number" ||
    !Number.isInteger(raw.wire_nodes) ||
    raw.wire_nodes < MIN_WIRE_NODES ||
    raw.wire_nodes > MAX_WIRE_NODES
  ) {
    throw new Error("Invalid snapshot wire_nodes");
  }
  if (raw.max_steps !== parameters.max_steps) {
    throw new Error("Snapshot max_steps disagrees with parameters");
  }
  if (!finite(raw.route_length_mm) || raw.route_length_mm <= 0) {
    throw new Error("Invalid snapshot route_length_mm");
  }
  const route_polyline_ras = parsePolyline(
    raw.route_polyline_ras,
    MAX_ROUTE_POINTS,
    "route_polyline_ras",
  );
  if (
    dist3(route_polyline_ras[0], wire_start_ras) > 1e-2 ||
    dist3(route_polyline_ras[route_polyline_ras.length - 1], snapped_target_ras) > 1e-2
  ) {
    throw new Error("route_polyline_ras endpoints disagree with anchors");
  }

  if (
    typeof raw.done !== "boolean" ||
    typeof raw.reached !== "boolean" ||
    typeof raw.diverged !== "boolean" ||
    typeof raw.false_claim !== "boolean" ||
    typeof raw.off_route !== "boolean"
  ) {
    throw new Error("Invalid interactive session state flags");
  }
  if (raw.reached && raw.diverged) {
    throw new Error("Session cannot be both reached and diverged");
  }

  let ended_by: string | null = null;
  let claimed_reached: boolean | null = null;
  if (!raw.done) {
    if (
      raw.reached ||
      raw.diverged ||
      raw.ended_by !== null ||
      raw.claimed_reached !== null ||
      raw.false_claim
    ) {
      throw new Error("Active session cannot carry terminal flags");
    }
  } else {
    if (
      typeof raw.ended_by !== "string" ||
      raw.ended_by.length < 1 ||
      raw.ended_by.length > 64
    ) {
      throw new Error("Completed session requires ended_by reason");
    }
    ended_by = raw.ended_by;
    if (raw.claimed_reached !== null && typeof raw.claimed_reached !== "boolean") {
      throw new Error("Invalid claimed_reached");
    }
    claimed_reached = raw.claimed_reached;
    if (raw.false_claim !== (Boolean(claimed_reached) && !raw.reached)) {
      throw new Error("false_claim disagrees with claimed_reached and reached");
    }
  }

  if (
    typeof raw.step !== "number" ||
    !Number.isInteger(raw.step) ||
    raw.step < 0 ||
    raw.step > parameters.max_steps ||
    typeof raw.command_count !== "number" ||
    !Number.isInteger(raw.command_count) ||
    raw.command_count < 0
  ) {
    throw new Error("Invalid interactive session counters");
  }

  if (
    !finite(raw.wire_fed_mm) ||
    !finite(raw.left_mm) ||
    raw.left_mm < 0 ||
    !finite(raw.progress) ||
    raw.progress < 0 ||
    raw.progress > 1 ||
    !finite(raw.overlap_mm) ||
    raw.overlap_mm < 0 ||
    !finite(raw.max_overlap_mm) ||
    raw.max_overlap_mm + 1e-6 < raw.overlap_mm ||
    !finite(raw.wall_n) ||
    raw.wall_n < 0 ||
    !finite(raw.peak_wall_force_n) ||
    raw.peak_wall_force_n + 1e-6 < raw.wall_n
  ) {
    throw new Error("Invalid interactive session telemetry");
  }

  let bend_r_mm: number | null = null;
  if (raw.bend_r_mm !== null) {
    if (!finite(raw.bend_r_mm) || raw.bend_r_mm <= 0) {
      throw new Error("Invalid bend_r_mm");
    }
    bend_r_mm = raw.bend_r_mm;
  }
  let tightest_bend_mm: number | null = null;
  if (raw.tightest_bend_mm !== null) {
    if (!finite(raw.tightest_bend_mm) || raw.tightest_bend_mm <= 0) {
      throw new Error("Invalid tightest_bend_mm");
    }
    if (bend_r_mm !== null && raw.tightest_bend_mm > bend_r_mm + 1e-2) {
      throw new Error("tightest_bend_mm exceeds bend_r_mm");
    }
    tightest_bend_mm = raw.tightest_bend_mm;
  } else if (bend_r_mm !== null) {
    throw new Error("tightest_bend_mm missing while bend_r_mm is set");
  }

  if (
    !finite(raw.hub_deg) ||
    !finite(raw.tip_deg) ||
    !finite(raw.torque_lag_deg) ||
    !finite(raw.max_torque_lag_deg) ||
    raw.torque_lag_deg < 0 ||
    Math.abs(
      raw.torque_lag_deg - Math.round(Math.abs(raw.hub_deg - raw.tip_deg) * 10) / 10,
    ) > 0.15 ||
    raw.max_torque_lag_deg + 1e-6 < raw.torque_lag_deg
  ) {
    throw new Error("Invalid interactive session twist or torque lag");
  }

  if (!Array.isArray(raw.nodes_ras) || raw.nodes_ras.length !== raw.wire_nodes) {
    throw new Error("Invalid snapshot nodes_ras");
  }
  const nodes_ras = raw.nodes_ras.map((pt) => parseVec3(pt, "wire node"));
  const tip_ras = parseVec3(raw.tip_ras, "tip_ras");
  if (dist3(tip_ras, nodes_ras[nodes_ras.length - 1]) > 1e-3) {
    throw new Error("Snapshot tip_ras disagrees with final wire node");
  }

  const view = parseView(raw.view);
  const fluoro_png_base64 = parseFluoroPngBase64(raw.fluoro_png_base64, !raw.diverged);
  if (typeof raw.last_message !== "string" || raw.last_message.length > 256) {
    throw new Error("Invalid last_message");
  }

  return {
    job_sha256: raw.job_sha256,
    method: LUMEN_SESSION_METHOD,
    lumen_commit: LUMEN_SOURCE_COMMIT,
    newton_commit: NEWTON_SOURCE_COMMIT,
    warp_version: WARP_VERSION,
    clinical_validation: false,
    device_calibrated: false,
    operator_confirmation_required: true,
    spatial_units: "mm",
    coordinate_system: "RAS",
    grid_shape: [raw.grid_shape[0], raw.grid_shape[1], raw.grid_shape[2]],
    tree_cache_hit: raw.tree_cache_hit,
    wall_error_mm: {
      median_mm: raw.wall_error_mm.median_mm,
      p95_mm: raw.wall_error_mm.p95_mm,
      max_mm: raw.wall_error_mm.max_mm,
    },
    target_ras,
    snapped_target_ras,
    target_snap_distance_mm: raw.target_snap_distance_mm,
    entry_source: expectedEntrySource,
    entry_ras,
    wire_start_ras,
    guide_mode: expectedGuideMode,
    guide_radius_mm,
    wire_requested: parameters.wire,
    wire_resolved: raw.wire_resolved,
    device_radius_mm: raw.device_radius_mm,
    wire_nodes: raw.wire_nodes,
    max_steps: raw.max_steps,
    route_length_mm: raw.route_length_mm,
    route_polyline_ras,
    done: raw.done,
    reached: raw.reached,
    diverged: raw.diverged,
    ended_by,
    claimed_reached,
    false_claim: raw.false_claim,
    step: raw.step,
    command_count: raw.command_count,
    wire_fed_mm: raw.wire_fed_mm,
    left_mm: raw.left_mm,
    progress: raw.progress,
    overlap_mm: raw.overlap_mm,
    max_overlap_mm: raw.max_overlap_mm,
    wall_n: raw.wall_n,
    peak_wall_force_n: raw.peak_wall_force_n,
    bend_r_mm,
    tightest_bend_mm,
    hub_deg: raw.hub_deg,
    tip_deg: raw.tip_deg,
    torque_lag_deg: raw.torque_lag_deg,
    max_torque_lag_deg: raw.max_torque_lag_deg,
    off_route: raw.off_route,
    nodes_ras,
    tip_ras,
    view,
    fluoro_png_base64,
    last_message: raw.last_message,
    physics_disclosure: [...PHYSICS_DISCLOSURE],
  };
}

export function parseLumenSessionResponse(
  raw: unknown,
  expected: Identity,
  expectedSessionId?: string,
): LumenSessionEnvelope {
  if (!isRecord(raw)) throw new Error("Invalid interactive session response");
  assertExactKeys(
    raw,
    [
      "kind",
      "case_id",
      "image_sha256",
      "artifact_version",
      "reference_revision",
      "session_id",
      "active",
      "dependencies",
      "parameters",
      "state",
    ],
    "interactive session envelope",
  );
  if (
    raw.kind !== "lumen-nav-session" ||
    raw.case_id !== expected.case_id ||
    raw.image_sha256 !== expected.image_sha256 ||
    raw.artifact_version !== expected.artifact_version ||
    raw.reference_revision !== expected.reference_revision
  ) {
    throw new Error("Interactive session response does not match active case identity");
  }
  if (!sessionIdValid(raw.session_id)) {
    throw new Error("Invalid interactive session_id");
  }
  if (expectedSessionId !== undefined && raw.session_id !== expectedSessionId) {
    throw new Error("Interactive session_id mismatch");
  }
  if (typeof raw.active !== "boolean") {
    throw new Error("Invalid interactive session active flag");
  }
  validateDependencies(raw.dependencies, expected);
  const parameters = parseParameters(raw.parameters);
  const state = parseSnapshot(raw.state, parameters);
  if (raw.active !== !state.done) {
    throw new Error("Interactive session active flag disagrees with state.done");
  }
  return {
    kind: "lumen-nav-session",
    case_id: expected.case_id,
    image_sha256: expected.image_sha256,
    artifact_version: expected.artifact_version,
    reference_revision: expected.reference_revision,
    session_id: raw.session_id,
    active: raw.active,
    parameters,
    state,
  };
}

export function parseLumenSessionClose(
  raw: unknown,
  expectedCaseId: string,
  expectedSessionId: string,
): { closed: boolean } {
  if (!isRecord(raw)) throw new Error("Invalid interactive session close response");
  assertExactKeys(
    raw,
    ["kind", "case_id", "session_id", "closed"],
    "interactive session close response",
  );
  if (
    raw.kind !== "lumen-nav-session" ||
    raw.case_id !== expectedCaseId ||
    raw.session_id !== expectedSessionId ||
    typeof raw.closed !== "boolean"
  ) {
    throw new Error("Interactive session close response mismatch");
  }
  return { closed: raw.closed };
}
