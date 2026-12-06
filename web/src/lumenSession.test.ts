import { describe, expect, test } from "vitest";
import { angleLabel } from "./carmGeometry";
import {
  LUMEN_SESSION_ALGORITHM_VERSION,
  LUMEN_SESSION_METHOD,
  LUMEN_SOURCE_COMMIT,
  NEWTON_SOURCE_COMMIT,
  PHYSICS_DISCLOSURE,
  WARP_VERSION,
  parseLumenSessionClose,
  parseLumenSessionResponse,
} from "./lumenSession";
import type { Identity } from "./territoryWorkflow";

const IDENTITY: Identity = {
  case_id: "case-session-ui-1",
  image_sha256: "a".repeat(64),
  artifact_version: "1",
  reference_revision: "b".repeat(64),
};

// Minimal valid 1x1 PNG encoded in base64 (starts with PNG magic header iVBORw0KGgo).
const TINY_PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg==";

function sampleEnvelope(overrides: {
  active?: boolean;
  done?: boolean;
  reached?: boolean;
  diverged?: boolean;
  claimed?: boolean | null;
  lao?: number;
  cra?: number;
} = {}) {
  const done = overrides.done ?? false;
  const reached = overrides.reached ?? false;
  const diverged = overrides.diverged ?? false;
  const claimed = overrides.claimed ?? null;
  const active = overrides.active ?? !done;
  const lao = overrides.lao ?? 0;
  const cra = overrides.cra ?? 0;
  const nodes = [
    [0, 0, 2],
    [0, 0, 4],
    [0, 0, 6],
    [0, 0, 8],
    [0, 0, 10],
    [0, 0, 12],
  ];
  return {
    kind: "lumen-nav-session",
    ...IDENTITY,
    session_id: "sess_abc123",
    active,
    dependencies: {
      case_id: IDENTITY.case_id,
      image_sha256: IDENTITY.image_sha256,
      artifact_version: IDENTITY.artifact_version,
      source_revision: IDENTITY.reference_revision,
      algorithm_version: LUMEN_SESSION_ALGORITHM_VERSION,
      masks: {
        vessel: {
          candidate_id: "cand-v-1",
          mask_sha256: "c".repeat(64),
          segmentation_revision: 1,
        },
      },
    },
    parameters: {
      target_ras: [0, 0, 20],
      entry_ras: [0, 0, 2],
      wire: "micro",
      guide_radius_mm: 2.5,
      max_steps: 200,
      initial_lao_deg: 0,
      initial_cra_deg: 0,
    },
    state: {
      job_sha256: "d".repeat(64),
      method: LUMEN_SESSION_METHOD,
      lumen_commit: LUMEN_SOURCE_COMMIT,
      newton_commit: NEWTON_SOURCE_COMMIT,
      warp_version: WARP_VERSION,
      clinical_validation: false,
      device_calibrated: false,
      operator_confirmation_required: true,
      spatial_units: "mm",
      coordinate_system: "RAS",
      grid_shape: [44, 40, 60],
      tree_cache_hit: true,
      wall_error_mm: { median_mm: 0.14, p95_mm: 0.36, max_mm: 0.72 },
      target_ras: [0, 0, 20],
      snapped_target_ras: [0, 0, 19.5],
      target_snap_distance_mm: 0.5,
      entry_source: "operator",
      entry_ras: [0, 0, 2],
      wire_start_ras: [0, 0, 2],
      guide_mode: "explicit_mm",
      guide_radius_mm: 2.5,
      wire_requested: "micro",
      wire_resolved: "micro",
      device_radius_mm: 0.2,
      wire_nodes: 6,
      max_steps: 200,
      route_length_mm: 18.0,
      route_polyline_ras: [
        [0, 0, 2],
        [0, 0, 10],
        [0, 0, 19.5],
      ],
      done,
      reached,
      diverged,
      ended_by: done
        ? diverged
          ? "diverged"
          : claimed
            ? "claimed"
            : "gave up"
        : null,
      claimed_reached: done ? claimed : null,
      false_claim: done ? Boolean(claimed) && !reached : false,
      step: 3,
      command_count: 1,
      wire_fed_mm: 4.0,
      left_mm: 8.5,
      progress: reached ? 1.0 : 0.45,
      overlap_mm: 0.02,
      max_overlap_mm: 0.05,
      wall_n: 0.04,
      peak_wall_force_n: 0.08,
      bend_r_mm: 5.5,
      tightest_bend_mm: 4.2,
      hub_deg: 30.0,
      tip_deg: 25.0,
      torque_lag_deg: 5.0,
      max_torque_lag_deg: 6.5,
      off_route: false,
      nodes_ras: nodes,
      tip_ras: [...nodes[nodes.length - 1]],
      view: {
        lao_deg: lao,
        cra_deg: cra,
        field_mm: 90.0,
        angle_label: angleLabel(lao, cra),
      },
      fluoro_png_base64: diverged ? null : TINY_PNG_B64,
      last_message: "Moved +4.0 mm, turned +30 deg.",
      physics_disclosure: [...PHYSICS_DISCLOSURE],
    },
  };
}

describe("parseLumenSessionResponse", () => {
  test("accepts active, finished false-claim, and diverged responses", () => {
    const active = parseLumenSessionResponse(sampleEnvelope(), IDENTITY, "sess_abc123");
    expect(active.active).toBe(true);
    expect(active.state.fluoro_png_base64).toBe(TINY_PNG_B64);

    const falseClaim = parseLumenSessionResponse(
      sampleEnvelope({ done: true, reached: false, claimed: true }),
      IDENTITY,
    );
    expect(falseClaim.active).toBe(false);
    expect(falseClaim.state.false_claim).toBe(true);

    const diverged = parseLumenSessionResponse(
      sampleEnvelope({ done: true, diverged: true }),
      IDENTITY,
    );
    expect(diverged.state.fluoro_png_base64).toBeNull();
  });

  test("rejects tampered PNG, provenance, angle_label, identity, active mismatch, and extra keys", () => {
    const badPng = sampleEnvelope();
    badPng.state.fluoro_png_base64 = btoa("not-a-valid-png-file");
    expect(() => parseLumenSessionResponse(badPng, IDENTITY)).toThrow(/PNG/);

    const missingPng = sampleEnvelope();
    missingPng.state.fluoro_png_base64 = null;
    expect(() => parseLumenSessionResponse(missingPng, IDENTITY)).toThrow(/Missing fluoroscopy/);

    const badClinical = sampleEnvelope();
    (badClinical.state as Record<string, unknown>).clinical_validation = true;
    expect(() => parseLumenSessionResponse(badClinical, IDENTITY)).toThrow(/provenance/);

    const badLabel = sampleEnvelope({ lao: 30, cra: 15 });
    badLabel.state.view.angle_label = "LAO 90.0 / CRA 0.0";
    expect(() => parseLumenSessionResponse(badLabel, IDENTITY)).toThrow(/angle_label/);

    const badActive = sampleEnvelope({ done: true, active: true });
    expect(() => parseLumenSessionResponse(badActive, IDENTITY)).toThrow(/active/);

    const badIdentity = sampleEnvelope();
    badIdentity.artifact_version = "99";
    expect(() => parseLumenSessionResponse(badIdentity, IDENTITY)).toThrow(/identity/);

    expect(() =>
      parseLumenSessionResponse(sampleEnvelope(), IDENTITY, "other_session"),
    ).toThrow(/session_id mismatch/);

    const extraKey = sampleEnvelope() as Record<string, unknown>;
    extraKey.unexpected = 123;
    expect(() => parseLumenSessionResponse(extraKey, IDENTITY)).toThrow(/fields/);
  });

  test("parseLumenSessionClose validates exact shape and identifiers", () => {
    expect(
      parseLumenSessionClose(
        {
          kind: "lumen-nav-session",
          case_id: IDENTITY.case_id,
          session_id: "sess_abc123",
          closed: true,
        },
        IDENTITY.case_id,
        "sess_abc123",
      ),
    ).toEqual({ closed: true });

    expect(() =>
      parseLumenSessionClose(
        {
          kind: "lumen-nav-session",
          case_id: "other",
          session_id: "sess_abc123",
          closed: true,
        },
        IDENTITY.case_id,
        "sess_abc123",
      ),
    ).toThrow(/mismatch/);
  });
});
