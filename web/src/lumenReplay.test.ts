import { describe, expect, test } from "vitest";
import {
  buildReplayWireMeshes,
  LUMEN_REPLAY_METHOD,
  parseLumenNavReplay,
  PHYSICS_DISCLOSURE,
  wallForceColor,
  type LumenNavReplayResult,
} from "./lumenReplay";
import type { Identity } from "./territoryWorkflow";

const identity: Identity = {
  case_id: "case-replay-1",
  image_sha256: "a".repeat(64),
  artifact_version: "1",
  reference_revision: "b".repeat(64),
};

function sampleResult(): LumenNavReplayResult {
  return {
    job_sha256: "c".repeat(64),
    method: LUMEN_REPLAY_METHOD,
    lumen_commit: "199ed5a7feb9a3ac77fd889f892e0815bbb1e6d5",
    newton_commit: "6dfe7303d9ca50f7505cac31bee9885c813d89d7",
    warp_version: "1.16.0",
    clinical_validation: false,
    device_calibrated: false,
    operator_confirmation_required: true,
    spatial_units: "mm",
    coordinate_system: "RAS",
    grid_shape: [44, 40, 60],
    tree_cache_hit: true,
    wall_error_mm: { median_mm: 0.14, p95_mm: 0.36, max_mm: 0.72 },
    target_ras: [10, 0, 48],
    snapped_target_ras: [10, 0, 47.5],
    target_snap_distance_mm: 0.5,
    entry_source: "operator",
    entry_ras: [0, 0, 4],
    wire_start_ras: [0, 0, 4],
    guide_mode: "auto",
    guide_radius_mm: 2.5,
    wire_requested: "auto",
    wire_resolved: "micro",
    device_radius_mm: 0.2,
    wire_nodes: 5,
    dt_s: 0.02,
    max_steps: 120,
    route_length_mm: 45.2,
    route_polyline_ras: [
      [0, 0, 4],
      [4, 0, 26],
      [10, 0, 47.5],
    ],
    outcome: {
      reached: true,
      diverged: false,
      steps: 2,
      left_mm: 0.8,
      max_overlap_mm: 0.03,
      peak_wall_force_n: 0.42,
      tightest_bend_mm: 3.1,
      off_route_steps: 1,
      stall_count: 1,
      max_torque_lag_deg: 12.5,
    },
    hotspots: {
      peak_wall_force: { step: 1, point_ras: [3, 0, 24], wall_n: 0.42 },
      tightest_bend: { step: 1, point_ras: [4, 0, 26], bend_r_mm: 3.1 },
      stalls: [
        {
          step: 1,
          point_ras: [5, 0, 28],
          reason: "off_route",
          left_mm: 18.2,
        },
      ],
    },
    frames: [
      {
        step: 0,
        nodes_ras: [
          [0, 0, 4],
          [0, 0, 6],
          [0, 0, 8],
          [0, 0, 10],
          [0, 0, 12],
        ],
        tip_ras: [0, 0, 12],
        action: [0, 0],
        left_mm: 36.0,
        overlap_mm: 0,
        off_route: false,
        wall_n: 0,
        bend_r_mm: 14.0,
        hub_deg: 0,
        tip_deg: 0,
        torque_lag_deg: 0,
      },
      {
        step: 1,
        nodes_ras: [
          [1, 0, 20],
          [2, 0, 22],
          [3, 0, 24],
          [4, 0, 26],
          [5, 0, 28],
        ],
        tip_ras: [5, 0, 28],
        action: [-1, 0],
        left_mm: 18.2,
        overlap_mm: 0.03,
        off_route: true,
        wall_n: 0.42,
        bend_r_mm: 3.1,
        hub_deg: 40.0,
        tip_deg: 27.5,
        torque_lag_deg: 12.5,
      },
      {
        step: 2,
        nodes_ras: [
          [6, 0, 39],
          [7, 0, 41],
          [8, 0, 43],
          [9, 0, 45],
          [10, 0, 47],
        ],
        tip_ras: [10, 0, 47],
        action: [1, 0],
        left_mm: 0.8,
        overlap_mm: 0.01,
        off_route: false,
        wall_n: 0.09,
        bend_r_mm: 6.4,
        hub_deg: 40.0,
        tip_deg: 36.0,
        torque_lag_deg: 4.0,
      },
    ],
    physics_disclosure: [...PHYSICS_DISCLOSURE],
  };
}

function sampleEnvelope() {
  return {
    ...identity,
    kind: "lumen-nav-replay",
    current: {
      status: "current",
      result_id: "replay-id-1234567890",
      parameters: {
        target_ras: [10, 0, 48],
        entry_ras: [0, 0, 4],
        wire: "auto",
        guide_radius_mm: null,
        max_steps: 120,
      },
      parameters_sha256: "d".repeat(64),
      result: sampleResult(),
    },
  };
}

describe("lumenReplay contract and STL builders", () => {
  test("parses valid current, stale, and not_computed envelopes", () => {
    const parsed = parseLumenNavReplay(sampleEnvelope(), identity);
    expect(parsed.current.status).toBe("current");
    if (parsed.current.status === "current") {
      expect(parsed.current.result.frames).toHaveLength(3);
      expect(parsed.current.result.outcome.reached).toBe(true);
    }

    const absent = parseLumenNavReplay(
      {
        ...identity,
        kind: "lumen-nav-replay",
        current: { status: "not_computed", result: null },
      },
      identity,
    );
    expect(absent.current.status).toBe("not_computed");

    const stale = parseLumenNavReplay(
      {
        ...identity,
        kind: "lumen-nav-replay",
        current: { status: "stale", result_id: "old-id-1234567890", result: null },
      },
      identity,
    );
    expect(stale.current.status).toBe("stale");
  });

  test("rejects tampered provenance flags, wire mismatch, or invalid hotspots", () => {
    const badClinical = sampleEnvelope();
    (badClinical.current.result as unknown as Record<string, unknown>).clinical_validation = true;
    expect(() => parseLumenNavReplay(badClinical, identity)).toThrow(/provenance/);

    const badWire = sampleEnvelope();
    badWire.current.result.wire_requested = "0.035";
    badWire.current.result.wire_resolved = "micro";
    expect(() => parseLumenNavReplay(badWire, identity)).toThrow(/wire_resolved/);

    const badTip = sampleEnvelope();
    badTip.current.result.frames[1].tip_ras = [99, 0, 0];
    expect(() => parseLumenNavReplay(badTip, identity)).toThrow(/tip_ras/);

    const badHotspot = sampleEnvelope();
    badHotspot.current.result.hotspots.peak_wall_force!.step = 99;
    expect(() => parseLumenNavReplay(badHotspot, identity)).toThrow(/missing from stored frames/);

    const badIdentity = sampleEnvelope();
    badIdentity.artifact_version = "999";
    expect(() => parseLumenNavReplay(badIdentity, identity)).toThrow(/identity/);

    const badWarp = sampleEnvelope();
    badWarp.current.result.warp_version = "0.0.0";
    expect(() => parseLumenNavReplay(badWarp, identity)).toThrow(/provenance/);

    const badParamMatch = sampleEnvelope();
    badParamMatch.current.parameters.wire = "0.035";
    expect(() => parseLumenNavReplay(badParamMatch, identity)).toThrow(/disagrees with saved parameters/);

    const badOutcomeMax = sampleEnvelope();
    badOutcomeMax.current.result.outcome.peak_wall_force_n = 0.99;
    expect(() => parseLumenNavReplay(badOutcomeMax, identity)).toThrow(/outcome metrics/);

    const badStallLeft = sampleEnvelope();
    badStallLeft.current.result.hotspots.stalls[0].left_mm = 99.0;
    expect(() => parseLumenNavReplay(badStallLeft, identity)).toThrow(/left_mm/);

    const badDisclosure = sampleEnvelope();
    badDisclosure.current.result.physics_disclosure = ["tampered"];
    expect(() => parseLumenNavReplay(badDisclosure, identity)).toThrow(/physics_disclosure/);

    const badSnapDist = sampleEnvelope();
    badSnapDist.current.result.target_snap_distance_mm = 5.0;
    expect(() => parseLumenNavReplay(badSnapDist, identity)).toThrow(/target_snap_distance_mm/);

    const badEntryDrift = sampleEnvelope();
    badEntryDrift.current.result.entry_ras = [50, 0, 4];
    badEntryDrift.current.result.wire_start_ras = [50, 0, 4];
    badEntryDrift.current.result.route_polyline_ras[0] = [50, 0, 4];
    expect(() => parseLumenNavReplay(badEntryDrift, identity)).toThrow(/disagrees with saved parameters/);
  });

  test("builds 3D STL wire and tip meshes safely even with duplicate consecutive nodes", () => {
    const res = sampleResult();
    const lowColor = wallForceColor(0.0, 0.5, false);
    const highColor = wallForceColor(0.5, 0.5, false);
    const offRouteColor = wallForceColor(0.0, 0.5, true);
    expect(lowColor[2]).toBeGreaterThan(highColor[2]);
    expect(highColor[0]).toBe(255);
    expect(offRouteColor).toEqual([245, 110, 66, 255]);

    const meshes = buildReplayWireMeshes(res, 1, { showWire: true, showRoute: true });
    expect(meshes.map((m) => m.id)).toEqual([
      "lumen-replay-route",
      "lumen-replay-wire",
      "lumen-replay-tip",
    ]);
    for (const mesh of meshes) {
      // Binary STL header (80 bytes) + uint32 triangle count (4 bytes) + >= 1 triangle (50 bytes).
      expect(mesh.buffer.byteLength).toBeGreaterThanOrEqual(134);
    }

    // Duplicate consecutive wire nodes must be deduplicated without throwing.
    res.frames[0].nodes_ras = [
      [0, 0, 4],
      [0, 0, 4],
      [0, 0, 8],
      [0, 0, 8],
      [0, 0, 12],
    ];
    const dedupMeshes = buildReplayWireMeshes(res, 0, { showWire: true, showRoute: false });
    expect(dedupMeshes.map((m) => m.id)).toEqual(["lumen-replay-wire", "lumen-replay-tip"]);

    // Out-of-range frame index clamps safely to the last frame.
    const clamped = buildReplayWireMeshes(res, 999, { showWire: true, showRoute: false });
    expect(clamped.map((m) => m.id)).toEqual(["lumen-replay-wire", "lumen-replay-tip"]);
  });
});
