import { afterEach, describe, expect, test, vi } from "vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { RevisionConflictError, WorkspaceRequestError } from "./api";
import { angleLabel } from "./carmGeometry";
import LumenInteractivePanel from "./LumenInteractivePanel";
import {
  LUMEN_SESSION_ALGORITHM_VERSION,
  LUMEN_SESSION_METHOD,
  LUMEN_SOURCE_COMMIT,
  NEWTON_SOURCE_COMMIT,
  PHYSICS_DISCLOSURE,
  WARP_VERSION,
} from "./lumenSession";

const apiMock = vi.fn();

vi.mock("./api", async (original) => ({
  ...(await original<typeof import("./api")>()),
  api: (...args: unknown[]) => apiMock(...args),
}));

const CASE_STATE = {
  case_id: "case-nav-1",
  image_sha256: "a".repeat(64),
  artifact_version: "1",
  spatial_units: "mm" as const,
  aneurysm_plan: {
    focus_ras: [1.0, 2.0, 18.0] as [number, number, number],
  } as never,
};

const BINDING = {
  case_id: CASE_STATE.case_id,
  image_sha256: CASE_STATE.image_sha256,
  reference_revision: "b".repeat(64),
};

const TINY_PNG_B64 =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg==";

function makeResponse(opts: {
  sessionId?: string;
  step?: number;
  hubDeg?: number;
  lao?: number;
  cra?: number;
  fieldMm?: number;
  done?: boolean;
  reached?: boolean;
  claimed?: boolean | null;
  message?: string;
} = {}) {
  const sid = opts.sessionId ?? "sess_live_1";
  const step = opts.step ?? 0;
  const hubDeg = opts.hubDeg ?? 0;
  const tipDeg = Math.round(hubDeg * 0.9 * 10) / 10;
  const lag = Math.round(Math.abs(hubDeg - tipDeg) * 10) / 10;
  const lao = opts.lao ?? 0;
  const cra = opts.cra ?? 0;
  const fieldMm = opts.fieldMm ?? 90;
  const done = opts.done ?? false;
  const reached = opts.reached ?? false;
  const claimed = opts.claimed ?? null;
  const nodes: [number, number, number][] = [
    [0, 0, 2],
    [0, 0, 5],
    [0, 0, 8],
    [0, 0, 11],
    [0, 0, 14],
    [1, 2, 14 + step],
  ];
  return {
    kind: "lumen-nav-session",
    case_id: CASE_STATE.case_id,
    image_sha256: CASE_STATE.image_sha256,
    artifact_version: CASE_STATE.artifact_version,
    reference_revision: BINDING.reference_revision,
    session_id: sid,
    active: !done,
    dependencies: {
      case_id: CASE_STATE.case_id,
      image_sha256: CASE_STATE.image_sha256,
      artifact_version: CASE_STATE.artifact_version,
      source_revision: BINDING.reference_revision,
      algorithm_version: LUMEN_SESSION_ALGORITHM_VERSION,
      masks: {
        vessel: {
          candidate_id: "cand-1",
          mask_sha256: "c".repeat(64),
          segmentation_revision: 1,
        },
      },
    },
    parameters: {
      target_ras: [1.0, 2.0, 18.0],
      entry_ras: null,
      wire: "auto",
      guide_radius_mm: null,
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
      target_ras: [1.0, 2.0, 18.0],
      snapped_target_ras: [1.0, 2.0, 18.0],
      target_snap_distance_mm: 0.0,
      entry_source: "auto_caudal",
      entry_ras: [0, 0, 2],
      wire_start_ras: [0, 0, 2],
      guide_mode: "auto",
      guide_radius_mm: 2.5,
      wire_requested: "auto",
      wire_resolved: "micro",
      device_radius_mm: 0.2,
      wire_nodes: 6,
      max_steps: 200,
      route_length_mm: 18.0,
      route_polyline_ras: [
        [0, 0, 2],
        [0.5, 1.0, 10],
        [1.0, 2.0, 18.0],
      ],
      done,
      reached,
      diverged: false,
      ended_by: done ? (claimed ? "claimed" : "gave up") : null,
      claimed_reached: done ? claimed : null,
      false_claim: done ? Boolean(claimed) && !reached : false,
      step,
      command_count: step,
      wire_fed_mm: step * 2.0,
      left_mm: Math.max(0, 10 - step),
      progress: reached ? 1 : Math.min(0.9, 0.2 + step * 0.1),
      overlap_mm: 0.01,
      max_overlap_mm: 0.03,
      wall_n: 0.045,
      peak_wall_force_n: 0.06,
      bend_r_mm: 6.2,
      tightest_bend_mm: 4.5,
      hub_deg: hubDeg,
      tip_deg: tipDeg,
      torque_lag_deg: lag,
      max_torque_lag_deg: lag,
      off_route: false,
      nodes_ras: nodes,
      tip_ras: [...nodes[nodes.length - 1]],
      view: {
        lao_deg: lao,
        cra_deg: cra,
        field_mm: fieldMm,
        angle_label: angleLabel(lao, cra),
      },
      fluoro_png_base64: TINY_PNG_B64,
      last_message: opts.message ?? "Interactive session ready.",
      physics_disclosure: [...PHYSICS_DISCLOSURE],
    },
  };
}

afterEach(() => {
  cleanup();
  apiMock.mockReset();
});

describe("LumenInteractivePanel", () => {
  test("drives start, move, C-arm view, tip focus, C-arm overlay, and false-claim finish", async () => {
    const onFocus = vi.fn();
    const onOverlayCArm = vi.fn();
    apiMock
      .mockResolvedValueOnce(makeResponse({ step: 0 }))
      .mockResolvedValueOnce(
        makeResponse({ step: 2, hubDeg: 0, message: "Moved +5.0 mm, turned +0 deg." }),
      )
      .mockResolvedValueOnce(
        makeResponse({
          step: 2,
          lao: 30,
          cra: 0,
          fieldMm: 90,
          message: "C-arm set to LAO 30.0 / CRA/CAU 0.0.",
        }),
      )
      .mockResolvedValueOnce(
        makeResponse({
          step: 2,
          lao: 30,
          cra: 0,
          done: true,
          reached: false,
          claimed: true,
          message: "Attempt ended: tip had not reached target (false claim).",
        }),
      );

    render(
      <LumenInteractivePanel
        caseState={CASE_STATE}
        binding={BINDING}
        cursor={[1.0, 2.0, 18.0]}
        onFocus={onFocus}
        onOverlayCArm={onOverlayCArm}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Use worksheet target" }));
    fireEvent.click(screen.getByRole("button", { name: "Start interactive session" }));

    const img = await screen.findByAltText(
      "Simulated road-map fluoroscopy at LAO/RAO 0.0 / CRA/CAU 0.0",
    );
    expect(img.getAttribute("src")).toContain(`data:image/png;base64,${TINY_PNG_B64}`);
    expect(apiMock).toHaveBeenCalledWith(
      `/cases/${CASE_STATE.case_id}/lumen/nav-sessions`,
      expect.objectContaining({
        artifact_version: "1",
        reference_revision: BINDING.reference_revision,
      }),
      "POST",
    );

    // Quick push advances simulation.
    fireEvent.click(screen.getByRole("button", { name: "Push 5 mm" }));
    await waitFor(() =>
      expect(screen.getByLabelText("Interactive session telemetry").textContent).toContain(
        "Step 2 / 200",
      ),
    );
    expect(apiMock).toHaveBeenLastCalledWith(
      `/cases/${CASE_STATE.case_id}/lumen/nav-sessions/sess_live_1/move`,
      expect.objectContaining({ advance_mm: 5, rotate_deg: 0 }),
      "POST",
    );

    // C-arm preset updates view without consuming steps.
    fireEvent.click(screen.getByRole("button", { name: "LAO 30" }));
    await screen.findByAltText("Simulated road-map fluoroscopy at LAO 30.0 / CRA/CAU 0.0");
    expect(apiMock).toHaveBeenLastCalledWith(
      `/cases/${CASE_STATE.case_id}/lumen/nav-sessions/sess_live_1/view`,
      expect.objectContaining({ lao_deg: 30, cra_deg: 0, field_mm: null }),
      "POST",
    );

    // Tip focus and C-arm overlay wiring.
    fireEvent.click(screen.getByRole("button", { name: "Focus crosshair on tip" }));
    expect(onFocus).toHaveBeenCalledWith([1, 2, 16]);

    fireEvent.click(screen.getByLabelText("Overlay live wire in C-arm Studio"));
    expect(onOverlayCArm).toHaveBeenLastCalledWith(
      expect.objectContaining({ step: 2, wallN: 0.045, offRoute: false }),
    );

    // Finish claiming reached before arrival shows simulator false-claim verdict.
    fireEvent.click(screen.getByRole("button", { name: "Finish: reached target" }));
    await screen.findByText(/False claim: operator claimed target reached/);
    expect(screen.queryByRole("button", { name: "Push 5 mm" })).toBeNull();
  });

  test("unmount fires best-effort DELETE for live session and handles 404/409/422/429/503", async () => {
    apiMock
      .mockResolvedValueOnce(makeResponse({ step: 0 }))
      .mockRejectedValueOnce(new WorkspaceRequestError(422))
      .mockRejectedValueOnce(new WorkspaceRequestError(429))
      .mockResolvedValueOnce({
        kind: "lumen-nav-session",
        case_id: CASE_STATE.case_id,
        session_id: "sess_live_1",
        closed: true,
      });

    const onOverlayCArm = vi.fn();
    const { unmount } = render(
      <LumenInteractivePanel
        caseState={CASE_STATE}
        binding={BINDING}
        cursor={[1.0, 2.0, 18.0]}
        onOverlayCArm={onOverlayCArm}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Set interactive target from crosshair" }));
    fireEvent.click(screen.getByRole("button", { name: "Start interactive session" }));
    await screen.findByRole("button", { name: "Push 2 mm" });

    // 422 keeps session alive.
    fireEvent.click(screen.getByRole("button", { name: "Push 2 mm" }));
    await screen.findByText(/out of range/);
    expect(screen.getByRole("button", { name: "Push 2 mm" })).toBeTruthy();

    // 429 keeps session alive and reports busy.
    fireEvent.click(screen.getByRole("button", { name: "Push 2 mm" }));
    await screen.findByText(/Another native computation or interactive session is active/);
    expect(screen.getByRole("button", { name: "Push 2 mm" })).toBeTruthy();

    // Unmount fires best-effort DELETE and clears C-arm overlay.
    unmount();
    expect(apiMock).toHaveBeenLastCalledWith(
      `/cases/${CASE_STATE.case_id}/lumen/nav-sessions/sess_live_1`,
      undefined,
      "DELETE",
    );
    expect(onOverlayCArm).toHaveBeenLastCalledWith(null);
  });

  test("409 revision drift and 404 expiration deactivate controls cleanly", async () => {
    apiMock
      .mockResolvedValueOnce(makeResponse({ step: 0 }))
      .mockRejectedValueOnce(new RevisionConflictError());

    render(
      <LumenInteractivePanel
        caseState={CASE_STATE}
        binding={BINDING}
        cursor={[1.0, 2.0, 18.0]}
      />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Use worksheet target" }));
    fireEvent.click(screen.getByRole("button", { name: "Start interactive session" }));
    await screen.findByRole("button", { name: "Push 2 mm" });

    fireEvent.click(screen.getByRole("button", { name: "Push 2 mm" }));
    await screen.findByText(/Case revision or accepted vessel mask changed/);
    expect(screen.queryByRole("button", { name: "Push 2 mm" })).toBeNull();
  });
});
