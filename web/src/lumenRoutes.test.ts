import { describe, expect, test } from "vitest";
import {
  buildCArmHandoff,
  buildLumenRouteMeshes,
  LUMEN_METHOD,
  parseLumenAccessRoutes,
} from "./lumenRoutes";

const identity = {
  case_id: "case-1",
  image_sha256: "a".repeat(64),
  artifact_version: "1",
  reference_revision: "b".repeat(64),
};

export function sampleLumenEnvelope(overrides: Record<string, unknown> = {}) {
  return {
    ...identity,
    kind: "lumen-access-routes",
    current: {
      status: "current",
      result_id: "res-lumen-0000000001",
      parameters: {
        target_ras: [10, 12, 24],
        entry_ras: [0, 0, 4],
        guide_radius_mm: 2.5,
        max_routes: 3,
      },
      parameters_sha256: "c".repeat(64),
      result: {
        job_sha256: "d".repeat(64),
        method: LUMEN_METHOD,
        lumen_commit: "199ed5a7feb9a3ac77fd889f892e0815bbb1e6d5",
        clinical_validation: false,
        device_calibrated: false,
        operator_confirmation_required: true,
        spatial_units: "mm",
        coordinate_system: "RAS",
        grid_shape: [40, 40, 50],
        target_ras: [10, 12, 24],
        snapped_target_ras: [10, 12, 24],
        target_snap_distance_mm: 0,
        wall_error_mm: { median_mm: 0.18, p95_mm: 0.45, max_mm: 0.9 },
        tree_summary: {
          node_count: 3,
          edge_count: 2,
          total_length_mm: 42,
          cache_hit: false,
          edges: [
            {
              edge_id: "e0",
              node_a: "n0",
              node_b: "n1",
              length_mm: 20,
              median_diameter_mm: 5.5,
              polyline_ras: [
                [0, 0, 4],
                [0, 0, 16],
              ],
            },
            {
              edge_id: "e1",
              node_a: "n1",
              node_b: "n2",
              length_mm: 22,
              median_diameter_mm: 3.2,
              polyline_ras: [
                [0, 0, 16],
                [10, 12, 24],
              ],
            },
          ],
        },
        routes: [
          {
            rank: 1,
            entry_node_id: "n0",
            entry_ras: [0, 0, 4],
            entry_source: "operator",
            edge_ids: ["e0", "e1"],
            polyline_ras: [
              [0, 0, 4],
              [0, 0, 16],
              [10, 12, 24],
            ],
            length_mm: 32.5,
            chord_mm: 25.4,
            tortuosity_index: 1.28,
            min_lumen_diameter_mm: 3.1,
            median_lumen_diameter_mm: 4.4,
            narrowest_point_ras: [5, 6, 20],
            tightest_bend_radius_mm: 7.5,
            tightest_bend_point_ras: [0, 0, 16],
            junction_count: 1,
            worst_junction_angle_deg: 36.4,
            worst_junction_ras: [0, 0, 16],
            guide_parking: {
              mode: "explicit_mm",
              guide_radius_mm: 2.5,
              park_ras: [0, 0, 16],
              distance_from_entry_mm: 12.0,
              distal_micro_travel_mm: 20.5,
            },
            working_view: {
              focus_kind: "worst_junction",
              isocenter_ras: [0, 0, 16],
              primary_deg: 28,
              secondary_deg: -12,
              foreshortening_percent: 4.1,
              angle_label: "LAO 28.0 / CAU 12.0",
            },
            score: 2.45,
            score_components: {
              length_term: 0.325,
              caliber_term: 0.145,
              tortuosity_term: 0.7,
              bend_term: 0.53,
              junction_term: 0.75,
            },
          },
        ],
      },
    },
    ...overrides,
  };
}

describe("lumenRoutes parser and 3D mesh builders", () => {
  test("parses current, stale, and not_computed envelopes strictly", () => {
    const parsed = parseLumenAccessRoutes(sampleLumenEnvelope(), identity);
    expect(parsed.current.status).toBe("current");
    if (parsed.current.status === "current") {
      expect(parsed.current.result.routes[0].working_view.angle_label).toBe(
        "LAO 28.0 / CAU 12.0",
      );
      const meshes = buildLumenRouteMeshes(parsed.current.result, 1, {
        showRoute: true,
        showTree: true,
      });
      expect(meshes.map((m) => m.id)).toEqual([
        "lumen-vessel-tree",
        "lumen-access-route",
      ]);
      for (const mesh of meshes) {
        expect(mesh.buffer.byteLength).toBeGreaterThan(84);
      }
      const handoff = buildCArmHandoff(parsed.current.result.routes[0], "k1");
      expect(handoff.primaryDeg).toBe(28);
      expect(handoff.secondaryDeg).toBe(-12);
      expect(handoff.isocenter).toEqual([0, 0, 16]);
    }

    const notComputed = parseLumenAccessRoutes(
      sampleLumenEnvelope({ current: { status: "not_computed", result: null } }),
      identity,
    );
    expect(notComputed.current.status).toBe("not_computed");

    const stale = parseLumenAccessRoutes(
      sampleLumenEnvelope({
        current: { status: "stale", result_id: "res-old", result: null },
      }),
      identity,
    );
    expect(stale.current.status).toBe("stale");
  });

  test("rejects clinical claims, identity drift, and unsorted routes", () => {
    const wrongCase = sampleLumenEnvelope({ case_id: "other" });
    expect(() => parseLumenAccessRoutes(wrongCase, identity)).toThrow(
      /identity/i,
    );

    const clinical = structuredClone(sampleLumenEnvelope());
    (clinical.current as { result: { clinical_validation: boolean } }).result.clinical_validation =
      true;
    expect(() => parseLumenAccessRoutes(clinical, identity)).toThrow(
      /provenance/i,
    );

    const unsorted = structuredClone(sampleLumenEnvelope());
    const routes = (unsorted.current as { result: { routes: Record<string, unknown>[] } }).result
      .routes;
    routes.push({
      ...structuredClone(routes[0]),
      rank: 2,
      score: 0.5,
      score_components: {
        length_term: 0.5,
        caliber_term: 0,
        tortuosity_term: 0,
        bend_term: 0,
        junction_term: 0,
      },
    });
    expect(() => parseLumenAccessRoutes(unsorted, identity)).toThrow(/sorted/i);

    const badScore = structuredClone(sampleLumenEnvelope());
    (
      badScore.current as { result: { routes: { score: number }[] } }
    ).result.routes[0].score = 99;
    expect(() => parseLumenAccessRoutes(badScore, identity)).toThrow(
      /score_components/i,
    );

    const badSnap = structuredClone(sampleLumenEnvelope());
    (
      badSnap.current as { result: { target_snap_distance_mm: number } }
    ).result.target_snap_distance_mm = 3.5;
    expect(() => parseLumenAccessRoutes(badSnap, identity)).toThrow(
      /target_snap_distance_mm/i,
    );
  });
});
