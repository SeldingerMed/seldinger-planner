/** Strictly validated client contract and 3D STL builders for Lumen Phase 2 navigation replay.
 *
 * Mirrors planner/lumen_replay_contract.py. All coordinates are patient RAS millimeters.
 * Outputs are non-clinical, uncalibrated distal-wire simulation diagnostics.
 */
import type { SceneMesh } from "./devices/DeviceScene";
import { binarySTL, lineTubes } from "./devices/mesh";
import type { Vec3 } from "./obliqueSlice";
import type { Identity } from "./territoryWorkflow";

export const LUMEN_REPLAY_METHOD = "lumen_treenav_followpolicy_replay_v1";
export const LUMEN_SOURCE_COMMIT = "199ed5a7feb9a3ac77fd889f892e0815bbb1e6d5";
export const NEWTON_SOURCE_COMMIT = "6dfe7303d9ca50f7505cac31bee9885c813d89d7";
export const WARP_VERSION = "1.16.0";
export const WIRE_PRESETS = ["auto", "micro", "0.035"] as const;
export type LumenWirePreset = (typeof WIRE_PRESETS)[number];
export type LumenResolvedWire = "micro" | "0.035";

export const MIN_REPLAY_STEPS = 20;
export const MAX_REPLAY_STEPS = 300;
export const DEFAULT_REPLAY_STEPS = 120;
export const MAX_STORED_FRAMES = 120;
export const MIN_WIRE_NODES = 4;
export const MAX_WIRE_NODES = 32;
export const MAX_STALL_HOTSPOTS = 5;
export const MIN_GUIDE_RADIUS_MM = 0.5;
export const MAX_GUIDE_RADIUS_MM = 15.0;
export const MAX_TARGET_SNAP_MM = 25.0;
export const MAX_ENTRY_SNAP_MM = 15.0;

export const PHYSICS_DISCLOSURE = [
  "Simulates only the distal 30 mm of the guidewire driven kinematically at its proximal end; proximal shaft compliance and full-length torque attenuation are not modeled.",
  "Quasi-static settling per step with isotropic Coulomb wall friction (0.03); realistic inertia, whip, pulsatile blood flow, and deformable vessel walls are not modeled.",
  "Contact barrier engages 0.3 mm before wall contact; vessels narrower than about 1 mm can register wall load before geometric contact.",
  "Wall forces are device-referenced model units scaled to published Glidewire flexural rigidity, not clinically validated vessel injury or perforation thresholds.",
] as const;

const WIRE_RADIUS_MM: Record<LumenResolvedWire, number> = {
  micro: 0.2,
  "0.035": 0.45,
};

export type LumenReplayWallError = {
  median_mm: number;
  p95_mm: number;
  max_mm: number;
};

export type LumenReplayFrame = {
  step: number;
  nodes_ras: Vec3[];
  tip_ras: Vec3;
  action: [number, number];
  left_mm: number;
  overlap_mm: number;
  off_route: boolean;
  wall_n: number;
  bend_r_mm: number | null;
  hub_deg: number;
  tip_deg: number;
  torque_lag_deg: number;
};

export type LumenReplayOutcome = {
  reached: boolean;
  diverged: boolean;
  steps: number;
  left_mm: number;
  max_overlap_mm: number;
  peak_wall_force_n: number;
  tightest_bend_mm: number | null;
  off_route_steps: number;
  stall_count: number;
  max_torque_lag_deg: number;
};

export type LumenPeakWallHotspot = {
  step: number;
  point_ras: Vec3;
  wall_n: number;
};

export type LumenTightestBendHotspot = {
  step: number;
  point_ras: Vec3;
  bend_r_mm: number;
};

export type LumenStallHotspot = {
  step: number;
  point_ras: Vec3;
  reason: "off_route" | "pullback_probe";
  left_mm: number;
};

export type LumenReplayHotspots = {
  peak_wall_force: LumenPeakWallHotspot | null;
  tightest_bend: LumenTightestBendHotspot | null;
  stalls: LumenStallHotspot[];
};

export type LumenNavReplayResult = {
  job_sha256: string;
  method: typeof LUMEN_REPLAY_METHOD;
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
  dt_s: number;
  max_steps: number;
  route_length_mm: number;
  route_polyline_ras: Vec3[];
  outcome: LumenReplayOutcome;
  hotspots: LumenReplayHotspots;
  frames: LumenReplayFrame[];
  physics_disclosure: string[];
};

export type LumenNavReplayParameters = {
  target_ras: Vec3;
  entry_ras: Vec3 | null;
  wire: LumenWirePreset;
  guide_radius_mm: number | null;
  max_steps: number;
};

export type LumenNavReplayCurrent =
  | { status: "not_computed"; result: null }
  | { status: "stale"; result_id: string; result: null }
  | {
      status: "current";
      result_id: string;
      parameters: LumenNavReplayParameters;
      parameters_sha256: string;
      result: LumenNavReplayResult;
    };

export type LumenNavReplayEnvelope = Identity & {
  kind: "lumen-nav-replay";
  current: LumenNavReplayCurrent;
};

export type LumenReplayCArmOverlay = {
  identityKey: string;
  step: number;
  wire: Vec3[];
  wallN: number;
  offRoute: boolean;
};

const isRecord = (value: unknown): value is Record<string, unknown> =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const finite = (value: unknown): value is number =>
  typeof value === "number" && Number.isFinite(value);

const hex64 = (value: unknown): value is string =>
  typeof value === "string" && /^[a-f0-9]{64}$/.test(value);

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

function parseFrame(
  raw: unknown,
  wireNodes: number,
  prevStep: number,
  maxOutcomeStep: number,
): LumenReplayFrame {
  if (!isRecord(raw)) throw new Error("Invalid replay frame");
  const step = raw.step;
  if (
    typeof step !== "number" ||
    !Number.isInteger(step) ||
    step <= prevStep ||
    step > maxOutcomeStep
  ) {
    throw new Error("Invalid replay frame step");
  }
  if (!Array.isArray(raw.nodes_ras) || raw.nodes_ras.length !== wireNodes) {
    throw new Error("Invalid replay frame nodes_ras");
  }
  const nodes_ras = raw.nodes_ras.map((pt) => parseVec3(pt, "wire node"));
  const tip_ras = parseVec3(raw.tip_ras, "tip_ras");
  if (dist3(tip_ras, nodes_ras[nodes_ras.length - 1]) > 1e-3) {
    throw new Error("Frame tip_ras disagrees with final wire node");
  }
  if (
    !Array.isArray(raw.action) ||
    raw.action.length !== 2 ||
    !raw.action.every((v) => finite(v) && v >= -1 - 1e-6 && v <= 1 + 1e-6)
  ) {
    throw new Error("Invalid replay frame action");
  }
  if (
    !finite(raw.left_mm) ||
    raw.left_mm < 0 ||
    !finite(raw.overlap_mm) ||
    raw.overlap_mm < 0 ||
    !finite(raw.wall_n) ||
    raw.wall_n < 0 ||
    typeof raw.off_route !== "boolean"
  ) {
    throw new Error("Invalid replay frame scalar telemetry");
  }
  let bend_r_mm: number | null = null;
  if (raw.bend_r_mm !== null) {
    if (!finite(raw.bend_r_mm) || raw.bend_r_mm <= 0) {
      throw new Error("Invalid replay frame bend_r_mm");
    }
    bend_r_mm = raw.bend_r_mm;
  }
  if (
    !finite(raw.hub_deg) ||
    !finite(raw.tip_deg) ||
    !finite(raw.torque_lag_deg) ||
    raw.torque_lag_deg < 0 ||
    Math.abs(raw.torque_lag_deg - Math.round(Math.abs(raw.hub_deg - raw.tip_deg) * 10) / 10) >
      0.15
  ) {
    throw new Error("Invalid replay frame twist telemetry");
  }
  return {
    step,
    nodes_ras,
    tip_ras,
    action: [raw.action[0], raw.action[1]],
    left_mm: raw.left_mm,
    overlap_mm: raw.overlap_mm,
    off_route: raw.off_route,
    wall_n: raw.wall_n,
    bend_r_mm,
    hub_deg: raw.hub_deg,
    tip_deg: raw.tip_deg,
    torque_lag_deg: raw.torque_lag_deg,
  };
}

function parseOutcome(
  raw: unknown,
  maxSteps: number,
  frames: LumenReplayFrame[],
): LumenReplayOutcome {
  if (!isRecord(raw)) throw new Error("Invalid replay outcome");
  if (typeof raw.reached !== "boolean" || typeof raw.diverged !== "boolean") {
    throw new Error("Invalid replay outcome flags");
  }
  if (raw.reached && raw.diverged) {
    throw new Error("Replay outcome cannot be both reached and diverged");
  }
  const steps = raw.steps;
  if (
    typeof steps !== "number" ||
    !Number.isInteger(steps) ||
    steps < 0 ||
    steps > maxSteps ||
    frames[frames.length - 1].step !== steps
  ) {
    throw new Error("Invalid replay outcome steps");
  }
  const frameMaxOverlap = Math.max(...frames.map((f) => f.overlap_mm));
  const framePeakWall = Math.max(...frames.map((f) => f.wall_n));
  const frameMaxLag = Math.max(...frames.map((f) => f.torque_lag_deg));
  const storedOffRoute = frames.filter((f) => f.off_route).length;
  const bends = frames
    .map((f) => f.bend_r_mm)
    .filter((b): b is number => b !== null);
  if (
    !finite(raw.left_mm) ||
    raw.left_mm < 0 ||
    Math.abs(raw.left_mm - frames[frames.length - 1].left_mm) > 1e-2 ||
    !finite(raw.max_overlap_mm) ||
    raw.max_overlap_mm < 0 ||
    Math.abs(raw.max_overlap_mm - frameMaxOverlap) > 1e-3 ||
    !finite(raw.peak_wall_force_n) ||
    raw.peak_wall_force_n < 0 ||
    Math.abs(raw.peak_wall_force_n - framePeakWall) > 1e-5 ||
    !finite(raw.max_torque_lag_deg) ||
    raw.max_torque_lag_deg < 0 ||
    Math.abs(raw.max_torque_lag_deg - frameMaxLag) > 0.15
  ) {
    throw new Error("Invalid replay outcome metrics");
  }
  let tightest_bend_mm: number | null = null;
  if (bends.length === 0) {
    if (raw.tightest_bend_mm !== null) {
      throw new Error("Outcome tightest_bend_mm set when no frame has bend_r_mm");
    }
  } else {
    if (
      !finite(raw.tightest_bend_mm) ||
      raw.tightest_bend_mm <= 0 ||
      Math.abs(raw.tightest_bend_mm - Math.min(...bends)) > 1e-2
    ) {
      throw new Error("Invalid outcome tightest_bend_mm");
    }
    tightest_bend_mm = raw.tightest_bend_mm;
  }
  if (
    typeof raw.off_route_steps !== "number" ||
    !Number.isInteger(raw.off_route_steps) ||
    raw.off_route_steps < storedOffRoute ||
    raw.off_route_steps > steps + 1 ||
    typeof raw.stall_count !== "number" ||
    !Number.isInteger(raw.stall_count) ||
    raw.stall_count < 0 ||
    raw.stall_count > steps
  ) {
    throw new Error("Invalid outcome stall/off-route counts");
  }
  return {
    reached: raw.reached,
    diverged: raw.diverged,
    steps,
    left_mm: raw.left_mm,
    max_overlap_mm: raw.max_overlap_mm,
    peak_wall_force_n: raw.peak_wall_force_n,
    tightest_bend_mm,
    off_route_steps: raw.off_route_steps,
    stall_count: raw.stall_count,
    max_torque_lag_deg: raw.max_torque_lag_deg,
  };
}

function parseHotspots(
  raw: unknown,
  outcome: LumenReplayOutcome,
  frameByStep: Map<number, LumenReplayFrame>,
): LumenReplayHotspots {
  if (!isRecord(raw)) throw new Error("Invalid replay hotspots");
  let peak_wall_force: LumenPeakWallHotspot | null = null;
  if (raw.peak_wall_force !== null) {
    if (!isRecord(raw.peak_wall_force)) throw new Error("Invalid peak_wall_force hotspot");
    const step = raw.peak_wall_force.step;
    if (typeof step !== "number" || !Number.isInteger(step) || !frameByStep.has(step)) {
      throw new Error("peak_wall_force hotspot step missing from stored frames");
    }
    const wfFrame = frameByStep.get(step)!;
    if (
      !finite(raw.peak_wall_force.wall_n) ||
      raw.peak_wall_force.wall_n <= 0 ||
      Math.abs(raw.peak_wall_force.wall_n - outcome.peak_wall_force_n) > 1e-5 ||
      Math.abs(raw.peak_wall_force.wall_n - wfFrame.wall_n) > 1e-5
    ) {
      throw new Error("Invalid peak_wall_force wall_n");
    }
    peak_wall_force = {
      step,
      point_ras: parseVec3(raw.peak_wall_force.point_ras, "peak_wall_force point_ras"),
      wall_n: raw.peak_wall_force.wall_n,
    };
  } else if (outcome.peak_wall_force_n > 0) {
    throw new Error("Missing peak_wall_force hotspot");
  }

  let tightest_bend: LumenTightestBendHotspot | null = null;
  if (raw.tightest_bend !== null) {
    if (!isRecord(raw.tightest_bend)) throw new Error("Invalid tightest_bend hotspot");
    const step = raw.tightest_bend.step;
    if (typeof step !== "number" || !Number.isInteger(step) || !frameByStep.has(step)) {
      throw new Error("tightest_bend hotspot step missing from stored frames");
    }
    const bendFrame = frameByStep.get(step)!;
    if (
      !finite(raw.tightest_bend.bend_r_mm) ||
      raw.tightest_bend.bend_r_mm <= 0 ||
      outcome.tightest_bend_mm === null ||
      bendFrame.bend_r_mm === null ||
      Math.abs(raw.tightest_bend.bend_r_mm - outcome.tightest_bend_mm) > 1e-2 ||
      Math.abs(raw.tightest_bend.bend_r_mm - bendFrame.bend_r_mm) > 1e-2
    ) {
      throw new Error("Invalid tightest_bend bend_r_mm");
    }
    tightest_bend = {
      step,
      point_ras: parseVec3(raw.tightest_bend.point_ras, "tightest_bend point_ras"),
      bend_r_mm: raw.tightest_bend.bend_r_mm,
    };
  } else if (outcome.tightest_bend_mm !== null) {
    throw new Error("Missing tightest_bend hotspot");
  }

  if (
    !Array.isArray(raw.stalls) ||
    raw.stalls.length > MAX_STALL_HOTSPOTS ||
    outcome.stall_count < raw.stalls.length ||
    (outcome.stall_count <= MAX_STALL_HOTSPOTS && raw.stalls.length !== outcome.stall_count)
  ) {
    throw new Error("Invalid stall hotspots");
  }
  const stalls: LumenStallHotspot[] = [];
  let prevStep = -1;
  for (const item of raw.stalls) {
    if (!isRecord(item)) throw new Error("Invalid stall hotspot entry");
    const step = item.step;
    if (
      typeof step !== "number" ||
      !Number.isInteger(step) ||
      step <= prevStep ||
      !frameByStep.has(step)
    ) {
      throw new Error("Invalid stall hotspot step");
    }
    prevStep = step;
    if (item.reason !== "off_route" && item.reason !== "pullback_probe") {
      throw new Error("Invalid stall hotspot reason");
    }
    const stallFrame = frameByStep.get(step)!;
    if (
      !finite(item.left_mm) ||
      item.left_mm < 0 ||
      Math.abs(item.left_mm - stallFrame.left_mm) > 1e-2
    ) {
      throw new Error("Invalid stall hotspot left_mm");
    }
    stalls.push({
      step,
      point_ras: parseVec3(item.point_ras, "stall point_ras"),
      reason: item.reason,
      left_mm: item.left_mm,
    });
  }
  return { peak_wall_force, tightest_bend, stalls };
}

function parseResult(raw: unknown): LumenNavReplayResult {
  if (!isRecord(raw)) throw new Error("Invalid Lumen replay result");
  if (
    !hex64(raw.job_sha256) ||
    raw.method !== LUMEN_REPLAY_METHOD ||
    raw.lumen_commit !== LUMEN_SOURCE_COMMIT ||
    raw.newton_commit !== NEWTON_SOURCE_COMMIT ||
    raw.warp_version !== WARP_VERSION ||
    raw.clinical_validation !== false ||
    raw.device_calibrated !== false ||
    raw.operator_confirmation_required !== true ||
    raw.spatial_units !== "mm" ||
    raw.coordinate_system !== "RAS"
  ) {
    throw new Error("Invalid Lumen replay provenance flags");
  }
  if (
    !Array.isArray(raw.grid_shape) ||
    raw.grid_shape.length !== 3 ||
    !raw.grid_shape.every((n) => typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= 2048)
  ) {
    throw new Error("Invalid grid_shape");
  }
  if (typeof raw.tree_cache_hit !== "boolean") throw new Error("Invalid tree_cache_hit");
  if (
    !isRecord(raw.wall_error_mm) ||
    !finite(raw.wall_error_mm.median_mm) ||
    !finite(raw.wall_error_mm.p95_mm) ||
    !finite(raw.wall_error_mm.max_mm) ||
    raw.wall_error_mm.median_mm < 0 ||
    raw.wall_error_mm.p95_mm < raw.wall_error_mm.median_mm - 1e-9 ||
    raw.wall_error_mm.max_mm < raw.wall_error_mm.p95_mm - 1e-9
  ) {
    throw new Error("Invalid wall_error_mm");
  }
  const target_ras = parseVec3(raw.target_ras, "target_ras");
  const snapped_target_ras = parseVec3(raw.snapped_target_ras, "snapped_target_ras");
  if (
    !finite(raw.target_snap_distance_mm) ||
    raw.target_snap_distance_mm < 0 ||
    raw.target_snap_distance_mm > MAX_TARGET_SNAP_MM + 1e-3 ||
    Math.abs(raw.target_snap_distance_mm - dist3(target_ras, snapped_target_ras)) > 1e-3
  ) {
    throw new Error("Invalid target_snap_distance_mm");
  }
  if (raw.entry_source !== "operator" && raw.entry_source !== "auto_caudal") {
    throw new Error("Invalid entry_source");
  }
  const entry_ras = parseVec3(raw.entry_ras, "entry_ras");
  const wire_start_ras = parseVec3(raw.wire_start_ras, "wire_start_ras");
  if (raw.guide_mode !== "auto" && raw.guide_mode !== "explicit_mm") {
    throw new Error("Invalid guide_mode");
  }
  let guide_radius_mm: number | null = null;
  if (raw.guide_radius_mm !== null) {
    if (
      !finite(raw.guide_radius_mm) ||
      raw.guide_radius_mm < MIN_GUIDE_RADIUS_MM ||
      raw.guide_radius_mm > MAX_GUIDE_RADIUS_MM
    ) {
      throw new Error("Invalid guide_radius_mm");
    }
    guide_radius_mm = raw.guide_radius_mm;
  } else if (raw.guide_mode === "explicit_mm") {
    throw new Error("explicit_mm guide_mode requires guide_radius_mm");
  }

  if (
    raw.wire_requested !== "auto" &&
    raw.wire_requested !== "micro" &&
    raw.wire_requested !== "0.035"
  ) {
    throw new Error("Invalid wire_requested");
  }
  if (raw.wire_resolved !== "micro" && raw.wire_resolved !== "0.035") {
    throw new Error("Invalid wire_resolved");
  }
  if (raw.wire_requested !== "auto" && raw.wire_resolved !== raw.wire_requested) {
    throw new Error("wire_resolved disagrees with wire_requested");
  }
  if (
    !finite(raw.device_radius_mm) ||
    Math.abs(raw.device_radius_mm - WIRE_RADIUS_MM[raw.wire_resolved]) > 1e-6
  ) {
    throw new Error("device_radius_mm disagrees with wire_resolved");
  }
  const wire_nodes = raw.wire_nodes;
  if (
    typeof wire_nodes !== "number" ||
    !Number.isInteger(wire_nodes) ||
    wire_nodes < MIN_WIRE_NODES ||
    wire_nodes > MAX_WIRE_NODES
  ) {
    throw new Error("Invalid wire_nodes");
  }
  if (!finite(raw.dt_s) || raw.dt_s <= 0 || raw.dt_s > 1) {
    throw new Error("Invalid dt_s");
  }
  const max_steps = raw.max_steps;
  if (
    typeof max_steps !== "number" ||
    !Number.isInteger(max_steps) ||
    max_steps < MIN_REPLAY_STEPS ||
    max_steps > MAX_REPLAY_STEPS
  ) {
    throw new Error("Invalid max_steps");
  }
  if (!finite(raw.route_length_mm) || raw.route_length_mm <= 0) {
    throw new Error("Invalid route_length_mm");
  }
  const route_polyline_ras = parsePolyline(raw.route_polyline_ras, 128, "route_polyline_ras");
  if (
    dist3(route_polyline_ras[0], wire_start_ras) > 1e-2 ||
    dist3(route_polyline_ras[route_polyline_ras.length - 1], snapped_target_ras) > 1e-2
  ) {
    throw new Error("route_polyline_ras endpoints disagree with wire_start_ras and snapped target");
  }
  if (!Array.isArray(raw.frames) || raw.frames.length < 1 || raw.frames.length > MAX_STORED_FRAMES) {
    throw new Error("Invalid replay frames");
  }
  if (!isRecord(raw.outcome) || typeof raw.outcome.steps !== "number" || !Number.isInteger(raw.outcome.steps)) {
    throw new Error("Invalid replay outcome steps");
  }
  const maxOutcomeStep = raw.outcome.steps;
  const frames: LumenReplayFrame[] = [];
  const frameByStep = new Map<number, LumenReplayFrame>();
  let prevStep = -1;
  for (const item of raw.frames) {
    const frame = parseFrame(item, wire_nodes, prevStep, maxOutcomeStep);
    frames.push(frame);
    frameByStep.set(frame.step, frame);
    prevStep = frame.step;
  }
  if (frames[0].step !== 0) throw new Error("Replay frames must start at step 0");
  const outcome = parseOutcome(raw.outcome, max_steps, frames);
  const hotspots = parseHotspots(raw.hotspots, outcome, frameByStep);
  if (
    !Array.isArray(raw.physics_disclosure) ||
    raw.physics_disclosure.length !== PHYSICS_DISCLOSURE.length ||
    !raw.physics_disclosure.every((line, i) => line === PHYSICS_DISCLOSURE[i])
  ) {
    throw new Error("Invalid physics_disclosure");
  }
  return {
    job_sha256: raw.job_sha256,
    method: LUMEN_REPLAY_METHOD,
    lumen_commit: raw.lumen_commit,
    newton_commit: raw.newton_commit,
    warp_version: raw.warp_version,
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
    entry_source: raw.entry_source,
    entry_ras,
    wire_start_ras,
    guide_mode: raw.guide_mode,
    guide_radius_mm,
    wire_requested: raw.wire_requested,
    wire_resolved: raw.wire_resolved,
    device_radius_mm: raw.device_radius_mm,
    wire_nodes,
    dt_s: raw.dt_s,
    max_steps,
    route_length_mm: raw.route_length_mm,
    route_polyline_ras,
    outcome,
    hotspots,
    frames,
    physics_disclosure: raw.physics_disclosure,
  };
}

export function parseLumenNavReplay(
  raw: unknown,
  expected: Identity,
): LumenNavReplayEnvelope {
  if (!isRecord(raw) || raw.kind !== "lumen-nav-replay") {
    throw new Error("Invalid Lumen navigation replay envelope");
  }
  if (
    raw.case_id !== expected.case_id ||
    raw.image_sha256 !== expected.image_sha256 ||
    raw.artifact_version !== expected.artifact_version ||
    raw.reference_revision !== expected.reference_revision
  ) {
    throw new Error("Lumen navigation replay identity disagrees with loaded case");
  }
  const cur = raw.current;
  if (!isRecord(cur) || typeof cur.status !== "string") {
    throw new Error("Invalid Lumen navigation replay status");
  }
  if (cur.status === "not_computed") {
    if (cur.result !== null) throw new Error("Contradictory absent replay");
    return { ...expected, kind: "lumen-nav-replay", current: { status: "not_computed", result: null } };
  }
  if (typeof cur.result_id !== "string" || !cur.result_id) {
    throw new Error("Invalid replay result_id");
  }
  if (cur.status === "stale") {
    if (cur.result !== null) throw new Error("Stale replay carries result");
    return {
      ...expected,
      kind: "lumen-nav-replay",
      current: { status: "stale", result_id: cur.result_id, result: null },
    };
  }
  if (cur.status !== "current" || !hex64(cur.parameters_sha256) || !isRecord(cur.parameters)) {
    throw new Error("Invalid current replay payload");
  }
  const p = cur.parameters;
  if (
    (p.wire !== "auto" && p.wire !== "micro" && p.wire !== "0.035") ||
    typeof p.max_steps !== "number" ||
    !Number.isInteger(p.max_steps) ||
    p.max_steps < MIN_REPLAY_STEPS ||
    p.max_steps > MAX_REPLAY_STEPS
  ) {
    throw new Error("Invalid replay parameters");
  }
  const parameters: LumenNavReplayParameters = {
    target_ras: parseVec3(p.target_ras, "parameters.target_ras"),
    entry_ras: p.entry_ras === null ? null : parseVec3(p.entry_ras, "parameters.entry_ras"),
    wire: p.wire,
    guide_radius_mm:
      p.guide_radius_mm === null
        ? null
        : finite(p.guide_radius_mm)
          ? p.guide_radius_mm
          : (() => {
              throw new Error("Invalid parameters.guide_radius_mm");
            })(),
    max_steps: p.max_steps,
  };
  const result = parseResult(cur.result);
  const expectedEntrySource =
    parameters.entry_ras === null ? "auto_caudal" : "operator";
  const expectedGuideMode =
    parameters.guide_radius_mm === null ? "auto" : "explicit_mm";
  if (
    dist3(result.target_ras, parameters.target_ras) > 1e-3 ||
    result.entry_source !== expectedEntrySource ||
    (parameters.entry_ras !== null &&
      dist3(result.entry_ras, parameters.entry_ras) > MAX_ENTRY_SNAP_MM + 1e-3) ||
    result.guide_mode !== expectedGuideMode ||
    (parameters.guide_radius_mm !== null &&
      (result.guide_radius_mm === null ||
        Math.abs(result.guide_radius_mm - parameters.guide_radius_mm) > 1e-6)) ||
    result.wire_requested !== parameters.wire ||
    result.max_steps !== parameters.max_steps
  ) {
    throw new Error("Lumen navigation replay result disagrees with saved parameters");
  }
  return {
    ...expected,
    kind: "lumen-nav-replay",
    current: {
      status: "current",
      result_id: cur.result_id,
      parameters,
      parameters_sha256: cur.parameters_sha256,
      result,
    },
  };
}

/** Map wire wall force (model N) and off-route status to an RGBA display color. */
export function wallForceColor(
  wallN: number,
  peakWallN: number,
  offRoute: boolean,
): [number, number, number, number] {
  if (offRoute) return [245, 110, 66, 255];
  const scale = Math.max(peakWallN, 0.25);
  const ratio = Math.max(0, Math.min(1, wallN / scale));
  if (ratio < 0.5) {
    const t = ratio * 2;
    return [
      Math.round(56 + (255 - 56) * t),
      Math.round(214 + (198 - 214) * t),
      Math.round(245 + (64 - 245) * t),
      255,
    ];
  }
  const t = (ratio - 0.5) * 2;
  return [255, Math.round(198 + (78 - 198) * t), Math.round(64 + (66 - 64) * t), 255];
}

function dedupRenderLine(points: Vec3[]): Vec3[] {
  const out: Vec3[] = [];
  for (const pt of points) {
    if (!pt.every((c) => Number.isFinite(c) && Math.abs(c) <= 100000)) continue;
    if (out.length === 0 || dist3(out[out.length - 1], pt) > 1e-5) {
      out.push(pt);
    }
  }
  return out;
}

/** Build NiiVue 3D STL tube meshes for the advancing guidewire at one replay frame. */
export function buildReplayWireMeshes(
  result: LumenNavReplayResult,
  frameIndex: number,
  options: { showWire?: boolean; showRoute?: boolean } = {},
): SceneMesh[] {
  const { showWire = true, showRoute = false } = options;
  const meshes: SceneMesh[] = [];
  if (showRoute) {
    const routeLine = dedupRenderLine(result.route_polyline_ras);
    if (routeLine.length >= 2) {
      meshes.push({
        id: "lumen-replay-route",
        buffer: binarySTL(lineTubes([routeLine], 0.14, 5)),
        color: [120, 200, 255, 255],
        opacity: 0.45,
      });
    }
  }
  if (!showWire || result.frames.length === 0) return meshes;
  const safeIndex = Math.max(0, Math.min(result.frames.length - 1, Math.trunc(frameIndex)));
  const frame = result.frames[safeIndex];
  const wireLine = dedupRenderLine(frame.nodes_ras);
  if (wireLine.length < 2) return meshes;
  const wireRadius = Math.max(0.28, result.device_radius_mm * 1.3);
  const color = wallForceColor(
    frame.wall_n,
    result.outcome.peak_wall_force_n,
    frame.off_route,
  );
  meshes.push({
    id: "lumen-replay-wire",
    buffer: binarySTL(lineTubes([wireLine], wireRadius, 6)),
    color,
    opacity: 0.98,
  });
  const tipSeg = wireLine.slice(-2);
  if (tipSeg.length === 2 && dist3(tipSeg[0], tipSeg[1]) > 1e-5) {
    meshes.push({
      id: "lumen-replay-tip",
      buffer: binarySTL(lineTubes([tipSeg], Math.max(0.45, result.device_radius_mm * 2.0), 6)),
      color: frame.off_route ? [255, 84, 54, 255] : [255, 255, 255, 255],
      opacity: 1,
    });
  }
  return meshes;
}
