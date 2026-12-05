import { afterEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import LumenAccessPanel from "./LumenAccessPanel";
import { LUMEN_METHOD } from "./lumenRoutes";
import type { Vec3 } from "./obliqueSlice";

const caseState = {
  case_id: "case-1",
  image_sha256: "a".repeat(64),
  artifact_version: "1",
  spatial_units: "mm" as const,
  aneurysm_plan: {
    lesion_label: "MCA bifurcation",
    location_note: "",
    focus_ras: [10, 12, 24] as Vec3,
    rupture_status: "unruptured" as const,
    clinical_context: "",
    measurement_links: {},
    options: [],
    questions: "",
  },
};

const binding = {
  case_id: "case-1",
  image_sha256: "a".repeat(64),
  reference_revision: "b".repeat(64),
};

function makeEnvelope(overrides: Record<string, unknown> = {}) {
  return {
    case_id: caseState.case_id,
    image_sha256: caseState.image_sha256,
    artifact_version: caseState.artifact_version,
    reference_revision: binding.reference_revision,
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

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("LumenAccessPanel", () => {
  test("computes routes, focuses hotspots, and hands off route to C-arm Studio", async () => {
    const envelope = makeEnvelope();
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        return new Response(JSON.stringify(envelope), { status: 200 });
      }
      return new Response(
        JSON.stringify({
          ...envelope,
          current: { status: "not_computed", result: null },
        }),
        { status: 200 },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const onFocus = vi.fn();
    const onSendToCArm = vi.fn();
    render(
      <LumenAccessPanel
        caseState={caseState}
        binding={binding}
        cursor={[10, 12, 24] as Vec3}
        onFocus={onFocus}
        onSendToCArm={onSendToCArm}
      />,
    );

    await screen.findByRole("button", { name: "Compute access routes" });
    fireEvent.click(
      screen.getByRole("button", { name: "Use worksheet target" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Compute access routes" }),
    );

    expect(await screen.findByText(/LAO 28.0 \/ CAU 12.0/)).toBeInTheDocument();
    expect(screen.getByText(/32.5 mm/)).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: "Focus narrowest pinch" }),
    );
    expect(onFocus).toHaveBeenCalledWith([5, 6, 20]);

    fireEvent.click(screen.getByRole("button", { name: "Focus guide park" }));
    expect(onFocus).toHaveBeenCalledWith([0, 0, 16]);

    fireEvent.click(
      screen.getByRole("button", { name: "Send to C-arm Studio" }),
    );
    expect(onSendToCArm).toHaveBeenCalledTimes(1);
    expect(onSendToCArm.mock.calls[0][0]).toMatchObject({
      routeRank: 1,
      primaryDeg: 28,
      secondaryDeg: -12,
      isocenter: [0, 0, 16],
    });
  });

  test("surfaces stale state and 409 conflict guidance cleanly", async () => {
    const staleEnvelope = makeEnvelope({
      current: { status: "stale", result_id: "res-old", result: null },
    });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          return new Response(
            JSON.stringify({ detail: "A current accepted vessel mask is required" }),
            { status: 409 },
          );
        }
        return new Response(JSON.stringify(staleEnvelope), { status: 200 });
      }),
    );

    render(
      <LumenAccessPanel
        caseState={caseState}
        binding={binding}
        cursor={[10, 12, 24] as Vec3}
      />,
    );

    expect(
      await screen.findByText(/Saved access routes are stale/i),
    ).toBeInTheDocument();
    fireEvent.click(
      screen.getByRole("button", { name: "Set target from crosshair" }),
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Compute access routes" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Accept a current millimeter vessel mask/i,
    );
  });
});
