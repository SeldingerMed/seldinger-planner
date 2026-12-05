import { afterEach, describe, expect, test, vi } from "vitest";
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import LumenReplayPanel from "./LumenReplayPanel";
import { LUMEN_REPLAY_METHOD } from "./lumenReplay";
import { RevisionConflictError, WorkspaceRequestError } from "./api";

const apiMock = vi.fn();

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: (...args: unknown[]) => apiMock(...args),
}));

const caseState = {
  case_id: "case-replay-1",
  image_sha256: "a".repeat(64),
  artifact_version: "1",
  spatial_units: "mm" as const,
  aneurysm_plan: {
    lesion_label: "Right MCA",
    location_note: "",
    rupture_status: "unruptured" as const,
    clinical_context: "",
    focus_ras: [10, 0, 48] as [number, number, number],
    measurement_links: {},
    questions: "",
    options: [],
  },
};

const binding = {
  case_id: "case-replay-1",
  image_sha256: "a".repeat(64),
  reference_revision: "b".repeat(64),
};

function currentEnvelope() {
  return {
    case_id: caseState.case_id,
    image_sha256: caseState.image_sha256,
    artifact_version: caseState.artifact_version,
    reference_revision: binding.reference_revision,
    kind: "lumen-nav-replay",
    current: {
      status: "current",
      result_id: "replay-1234567890abcdef",
      parameters: {
        target_ras: [10, 0, 48],
        entry_ras: [0, 0, 4],
        wire: "micro",
        guide_radius_mm: 2.5,
        max_steps: 90,
      },
      parameters_sha256: "d".repeat(64),
      result: {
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
        guide_mode: "explicit_mm",
        guide_radius_mm: 2.5,
        wire_requested: "micro",
        wire_resolved: "micro",
        device_radius_mm: 0.2,
        wire_nodes: 4,
        dt_s: 0.02,
        max_steps: 90,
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
            ],
            tip_ras: [0, 0, 10],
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
        physics_disclosure: [
          "Simulates only the distal 30 mm of the guidewire driven kinematically at its proximal end.",
        ],
      },
    },
  };
}

function notComputedEnvelope() {
  return {
    case_id: caseState.case_id,
    image_sha256: caseState.image_sha256,
    artifact_version: caseState.artifact_version,
    reference_revision: binding.reference_revision,
    kind: "lumen-nav-replay",
    current: { status: "not_computed", result: null },
  };
}

afterEach(() => {
  cleanup();
  apiMock.mockReset();
  vi.useRealTimers();
});

describe("LumenReplayPanel", () => {
  test("computes replay, scrubs frames, jumps to hotspots, and overlays wire in C-arm", async () => {
    apiMock.mockResolvedValueOnce(notComputedEnvelope());
    apiMock.mockResolvedValueOnce(currentEnvelope());
    const onFocus = vi.fn();
    const onOverlayCArm = vi.fn();

    render(
      <LumenReplayPanel
        caseState={caseState}
        binding={binding}
        cursor={[0, 0, 4]}
        onFocus={onFocus}
        onOverlayCArm={onOverlayCArm}
      />,
    );

    await waitFor(() => expect(apiMock).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "Use worksheet target" }));
    fireEvent.click(screen.getByRole("button", { name: "Set entry from crosshair" }));
    fireEvent.change(screen.getByLabelText("Replay wire preset"), {
      target: { value: "micro" },
    });
    fireEvent.change(screen.getByLabelText("Replay guide catheter radius (mm)"), {
      target: { value: "2.5" },
    });
    fireEvent.change(screen.getByLabelText("Replay max steps"), {
      target: { value: "90" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Run navigation rehearsal" }));

    await screen.findByText(/Outcome: reached target/);
    expect(apiMock).toHaveBeenLastCalledWith("/cases/case-replay-1/lumen/nav-replay", {
      artifact_version: "1",
      reference_revision: "b".repeat(64),
      parameters: {
        target_ras: [10, 0, 48],
        entry_ras: [0, 0, 4],
        wire: "micro",
        guide_radius_mm: 2.5,
        max_steps: 90,
      },
    });

    // Enable C-arm wire overlay and scrub to step 1 via peak wall force hotspot.
    fireEvent.click(screen.getByLabelText("Overlay wire in C-arm Studio"));
    expect(onOverlayCArm).toHaveBeenLastCalledWith(
      expect.objectContaining({ step: 0, offRoute: false }),
    );

    fireEvent.click(screen.getByRole("button", { name: /Peak wall force/ }));
    expect(onFocus).toHaveBeenCalledWith([3, 0, 24]);
    expect(screen.getByLabelText("Active replay frame telemetry").textContent).toContain(
      "OFF ROUTE",
    );
    expect(onOverlayCArm).toHaveBeenLastCalledWith(
      expect.objectContaining({ step: 1, offRoute: true, wallN: 0.42 }),
    );

    // Step forward to final frame.
    fireEvent.click(screen.getByRole("button", { name: "Step +1" }));
    expect(screen.getByLabelText("Active replay frame telemetry").textContent).toContain(
      "Step 2",
    );
    expect(onOverlayCArm).toHaveBeenLastCalledWith(
      expect.objectContaining({ step: 2, offRoute: false }),
    );
  });

  test("play/pause advances frames and auto-pauses at the end", async () => {
    vi.useFakeTimers();
    apiMock.mockResolvedValueOnce(currentEnvelope());

    render(
      <LumenReplayPanel
        caseState={caseState}
        binding={binding}
        cursor={[0, 0, 4]}
      />,
    );

    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByLabelText("Active replay frame telemetry").textContent).toContain(
      "Step 0",
    );

    fireEvent.click(screen.getByRole("button", { name: "Play" }));
    act(() => {
      vi.advanceTimersByTime(125);
    });
    expect(screen.getByLabelText("Active replay frame telemetry").textContent).toContain(
      "Step 1",
    );

    act(() => {
      vi.advanceTimersByTime(260);
    });
    expect(screen.getByLabelText("Active replay frame telemetry").textContent).toContain(
      "Step 2",
    );
    expect(screen.getByRole("button", { name: "Play" })).toBeTruthy();
  });

  test("surfaces 409, 429, and 503 errors cleanly", async () => {
    apiMock.mockRejectedValueOnce(new WorkspaceRequestError(503));
    render(
      <LumenReplayPanel
        caseState={caseState}
        binding={binding}
        cursor={[1, 2, 3]}
      />,
    );
    await screen.findByRole("alert");
    expect(screen.getByRole("alert").textContent).toContain("could not be verified");

    fireEvent.click(screen.getByRole("button", { name: "Set target from crosshair" }));
    apiMock.mockRejectedValueOnce(new RevisionConflictError("conflict"));
    fireEvent.click(screen.getByRole("button", { name: "Run navigation rehearsal" }));
    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toContain("Accept a current millimeter vessel mask"),
    );

    apiMock.mockRejectedValueOnce(new WorkspaceRequestError(429));
    fireEvent.click(screen.getByRole("button", { name: "Run navigation rehearsal" }));
    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toContain("Another native computation is running"),
    );
  });

  test("disables playback and hotspot buttons when parent workflow is locked", async () => {
    apiMock.mockResolvedValueOnce(currentEnvelope());
    render(
      <LumenReplayPanel
        caseState={caseState}
        binding={binding}
        cursor={[5, 6, 7]}
        disabled={true}
      />,
    );

    await screen.findByText(/Outcome: reached target/);
    expect(
      (screen.getByRole("button", { name: /Peak wall force/ }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole("button", { name: "Play" }) as HTMLButtonElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole("button", { name: "Run navigation rehearsal" }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
  });
});
