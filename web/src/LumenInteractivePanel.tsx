/** Lumen Phase 3 interactive guidewire rehearsal cockpit panel.
 *
 * Drives a persistent bounded Newton/Warp CPU worker via
 * /api/cases/{case_id}/lumen/nav-sessions, showing live contrast road-map
 * fluoroscopy PNG frames, C-arm angle controls, push/pull/rotate hand inputs,
 * mechanical telemetry, simulator-judged finish evaluation, NiiVue tip focus,
 * and optional live wire overlay in C-arm Studio.
 */
import { useEffect, useRef, useState } from "react";
import {
  api,
  RevisionConflictError,
  WorkspaceRequestError,
  type CaseState,
} from "./api";
import type { LumenReplayCArmOverlay } from "./lumenReplay";
import { parseLumenAccessRoutes } from "./lumenRoutes";
import {
  DEFAULT_SESSION_MAX_STEPS,
  MAX_ADVANCE_MM,
  MAX_CRA_DEG,
  MAX_FIELD_MM,
  MAX_GUIDE_RADIUS_MM,
  MAX_LAO_DEG,
  MAX_ROTATE_DEG,
  MAX_SESSION_MAX_STEPS,
  MIN_CRA_DEG,
  MIN_FIELD_MM,
  MIN_GUIDE_RADIUS_MM,
  MIN_LAO_DEG,
  MIN_SESSION_MAX_STEPS,
  parseLumenSessionClose,
  parseLumenSessionResponse,
  WIRE_PRESETS,
  type LumenSessionEnvelope,
  type LumenWirePreset,
} from "./lumenSession";
import type { Vec3 } from "./obliqueSlice";
import { stable, type Identity } from "./territoryWorkflow";

type Props = {
  caseState: Pick<
    CaseState,
    | "case_id"
    | "image_sha256"
    | "artifact_version"
    | "spatial_units"
    | "aneurysm_plan"
  >;
  binding: Pick<Identity, "case_id" | "image_sha256" | "reference_revision">;
  cursor: Vec3 | null;
  disabled?: boolean;
  onFocus?: (point: Vec3) => void;
  onOverlayCArm?: (overlay: LumenReplayCArmOverlay | null) => void;
  onBusy?: (busy: boolean) => void;
};

const formatPoint = (point: Vec3 | null) =>
  point ? `${point.map((v) => v.toFixed(1)).join(", ")} mm` : "Not set";

const VIEW_PRESETS: readonly { label: string; lao: number; cra: number }[] = [
  { label: "AP", lao: 0, cra: 0 },
  { label: "LAO 30", lao: 30, cra: 0 },
  { label: "RAO 30", lao: -30, cra: 0 },
  { label: "LAO 90", lao: 90, cra: 0 },
  { label: "CRA 20", lao: 0, cra: 20 },
  { label: "CAU 20", lao: 0, cra: -20 },
];

export default function LumenInteractivePanel({
  caseState,
  binding,
  cursor,
  disabled = false,
  onFocus,
  onOverlayCArm,
  onBusy,
}: Props) {
  const identity: Identity = {
    case_id: caseState.case_id,
    image_sha256: caseState.image_sha256,
    artifact_version: caseState.artifact_version,
    reference_revision: binding.reference_revision,
  };
  const allowed =
    caseState.spatial_units === "mm" &&
    binding.case_id === caseState.case_id &&
    binding.image_sha256 === caseState.image_sha256;
  const key = allowed ? stable(identity) : "";
  const live = useRef(key);
  live.current = key;
  const callbacks = useRef({ onBusy, onOverlayCArm });
  callbacks.current = { onBusy, onOverlayCArm };

  const [session, setSession] = useState<{
    key: string;
    data: LumenSessionEnvelope;
  } | null>(null);
  const activeSessionRef = useRef<{ caseId: string; sessionId: string } | null>(
    null,
  );

  // Setup state
  const [targetRas, setTargetRas] = useState<Vec3 | null>(null);
  const [entryRas, setEntryRas] = useState<Vec3 | null>(null);
  const [wire, setWire] = useState<LumenWirePreset>("auto");
  const [guideRadiusText, setGuideRadiusText] = useState("");
  const [maxStepsText, setMaxStepsText] = useState(
    String(DEFAULT_SESSION_MAX_STEPS),
  );

  // Interactive cockpit input state
  const [advanceText, setAdvanceText] = useState("4");
  const [rotateText, setRotateText] = useState("0");
  const [laoText, setLaoText] = useState("0");
  const [craText, setCraText] = useState("0");
  const [fieldText, setFieldText] = useState("90");
  const [overlayInCArm, setOverlayInCArm] = useState(false);

  const [localBusy, setLocalBusy] = useState(false);
  const [error, setError] = useState("");
  const busyCount = useRef(0);

  const begin = () => {
    const owner = callbacks.current.onBusy;
    busyCount.current++;
    setLocalBusy(true);
    owner?.(true);
    return () => {
      busyCount.current--;
      setLocalBusy(busyCount.current > 0);
      owner?.(busyCount.current > 0);
    };
  };

  function closeRemoteBestEffort(caseId: string, sessionId: string) {
    void api<unknown>(
      `/cases/${encodeURIComponent(caseId)}/lumen/nav-sessions/${encodeURIComponent(sessionId)}`,
      undefined,
      "DELETE",
    ).catch(() => {
      // Best-effort cleanup on unmount or case switch.
    });
  }

  useEffect(() => {
    live.current = key;
    setSession(null);
    setError("");
    setTargetRas(null);
    setEntryRas(null);
    setWire("auto");
    setGuideRadiusText("");
    setMaxStepsText(String(DEFAULT_SESSION_MAX_STEPS));
    setAdvanceText("4");
    setRotateText("0");
    setLaoText("0");
    setCraText("0");
    setFieldText("90");
    setOverlayInCArm(false);
    callbacks.current.onOverlayCArm?.(null);
    return () => {
      live.current = "";
      callbacks.current.onOverlayCArm?.(null);
      const pending = activeSessionRef.current;
      activeSessionRef.current = null;
      if (pending) {
        closeRemoteBestEffort(pending.caseId, pending.sessionId);
      }
    };
  }, [key]);

  const currentSession = session?.key === key ? session.data : null;
  const activeState = currentSession?.state ?? null;
  const sessionLive = Boolean(currentSession?.active && activeState && !activeState.done);
  const controlsDisabled = disabled || localBusy;

  useEffect(() => {
    if (!overlayInCArm || !activeState || !key) {
      callbacks.current.onOverlayCArm?.(null);
      return;
    }
    callbacks.current.onOverlayCArm?.({
      identityKey: key,
      step: activeState.step,
      wire: activeState.nodes_ras,
      wallN: activeState.wall_n,
      offRoute: activeState.off_route,
    });
  }, [overlayInCArm, activeState, key]);

  if (!allowed) return null;

  const worksheetTarget =
    caseState.aneurysm_plan?.focus_ras &&
    caseState.aneurysm_plan.focus_ras.length === 3
      ? ([...caseState.aneurysm_plan.focus_ras] as Vec3)
      : null;

  function applySessionEnvelope(owned: string, parsed: LumenSessionEnvelope) {
    setSession({ key: owned, data: parsed });
    setLaoText(String(parsed.state.view.lao_deg));
    setCraText(String(parsed.state.view.cra_deg));
    setFieldText(String(parsed.state.view.field_mm));
    activeSessionRef.current = parsed.active
      ? { caseId: parsed.case_id, sessionId: parsed.session_id }
      : null;
  }

  function handleCommandError(failure: unknown, kind: "start" | "command") {
    if (failure instanceof RevisionConflictError) {
      activeSessionRef.current = null;
      setSession((prev) =>
        prev
          ? {
              ...prev,
              data: { ...prev.data, active: false },
            }
          : null,
      );
      setError(
        "Case revision or accepted vessel mask changed. Reload the case and start a new interactive session.",
      );
      return;
    }
    if (failure instanceof WorkspaceRequestError) {
      if (failure.status === 404) {
        activeSessionRef.current = null;
        setSession((prev) =>
          prev
            ? {
                ...prev,
                data: { ...prev.data, active: false },
              }
            : null,
        );
        setError(
          "Interactive navigation session expired or closed. Start a new session to continue.",
        );
      } else if (failure.status === 422) {
        setError(
          kind === "start"
            ? "Anchors or session parameters are outside the source volume or invalid."
            : "Move or C-arm parameters were rejected as out of range.",
        );
      } else if (failure.status === 429) {
        setError(
          "Another native computation or interactive session is active. Wait a moment and retry.",
        );
      } else if (failure.status === 503) {
        activeSessionRef.current = null;
        setSession((prev) =>
          prev
            ? {
                ...prev,
                data: { ...prev.data, active: false },
              }
            : null,
        );
        setError(
          "Interactive navigation solver is unavailable or failed. Confirm the Lumen solver runtime is installed.",
        );
      } else {
        setError(`Interactive navigation request failed (${failure.status}).`);
      }
      return;
    }
    if (kind === "command") {
      const pending = activeSessionRef.current;
      activeSessionRef.current = null;
      if (pending) {
        closeRemoteBestEffort(pending.caseId, pending.sessionId);
      }
      setSession((prev) =>
        prev ? { ...prev, data: { ...prev.data, active: false } } : null,
      );
    }
    setError(
      kind === "start"
        ? "Interactive navigation session could not be started or verified."
        : "Interactive navigation command could not be completed or verified.",
    );
  }

  async function copyFromPhase1Routes() {
    const owned = key;
    const release = begin();
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/access-routes`,
      );
      if (live.current !== owned) return;
      const parsed = parseLumenAccessRoutes(raw, identity);
      if (parsed.current.status !== "current") {
        setError(
          "Compute current Lumen access routes first to copy their target and entry.",
        );
        return;
      }
      setTargetRas([...parsed.current.parameters.target_ras] as Vec3);
      setEntryRas(
        parsed.current.parameters.entry_ras
          ? ([...parsed.current.parameters.entry_ras] as Vec3)
          : null,
      );
      setGuideRadiusText(
        parsed.current.parameters.guide_radius_mm !== null
          ? String(parsed.current.parameters.guide_radius_mm)
          : "",
      );
    } catch (failure) {
      if (live.current !== owned) return;
      if (failure instanceof RevisionConflictError) {
        setError(
          "Case or access routes changed while reading. Reload the case and retry.",
        );
      } else {
        setError(
          "Current Lumen access routes could not be loaded to copy anchors.",
        );
      }
    } finally {
      release();
    }
  }

  async function startSession() {
    if (!targetRas) {
      setError(
        "Set a target anchor from the crosshair, worksheet, or access routes first.",
      );
      return;
    }
    if (
      entryRas &&
      entryRas[0] === targetRas[0] &&
      entryRas[1] === targetRas[1] &&
      entryRas[2] === targetRas[2]
    ) {
      setError("Entry and target anchors must be distinct.");
      return;
    }
    let guideRadius: number | null = null;
    const trimmedGuide = guideRadiusText.trim();
    if (trimmedGuide) {
      const parsedGuide = Number(trimmedGuide);
      if (
        !Number.isFinite(parsedGuide) ||
        parsedGuide < MIN_GUIDE_RADIUS_MM ||
        parsedGuide > MAX_GUIDE_RADIUS_MM
      ) {
        setError(
          `Guide catheter radius must be between ${MIN_GUIDE_RADIUS_MM} and ${MAX_GUIDE_RADIUS_MM} mm, or blank for auto.`,
        );
        return;
      }
      guideRadius = parsedGuide;
    }
    const parsedSteps = Number(maxStepsText.trim());
    if (
      !Number.isInteger(parsedSteps) ||
      parsedSteps < MIN_SESSION_MAX_STEPS ||
      parsedSteps > MAX_SESSION_MAX_STEPS
    ) {
      setError(
        `Max steps must be an integer between ${MIN_SESSION_MAX_STEPS} and ${MAX_SESSION_MAX_STEPS}.`,
      );
      return;
    }

    const owned = key;
    const release = begin();
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/nav-sessions`,
        {
          artifact_version: identity.artifact_version,
          reference_revision: identity.reference_revision,
          parameters: {
            target_ras: targetRas,
            entry_ras: entryRas,
            wire,
            guide_radius_mm: guideRadius,
            max_steps: parsedSteps,
            initial_lao_deg: 0,
            initial_cra_deg: 0,
          },
        },
        "POST",
      );
      const parsed = parseLumenSessionResponse(raw, identity);
      if (live.current !== owned) {
        if (parsed.active) {
          closeRemoteBestEffort(parsed.case_id, parsed.session_id);
        }
        return;
      }
      applySessionEnvelope(owned, parsed);
    } catch (failure) {
      if (live.current === owned) {
        handleCommandError(failure, "start");
      }
    } finally {
      release();
    }
  }

  async function sendMove(advanceMm: number, rotateDeg: number) {
    if (!currentSession || !sessionLive) return;
    if (
      !Number.isFinite(advanceMm) ||
      Math.abs(advanceMm) > MAX_ADVANCE_MM ||
      !Number.isFinite(rotateDeg) ||
      Math.abs(rotateDeg) > MAX_ROTATE_DEG
    ) {
      setError(
        `Advance must be within +/-${MAX_ADVANCE_MM} mm and rotation within +/-${MAX_ROTATE_DEG} deg.`,
      );
      return;
    }
    const owned = key;
    const sid = currentSession.session_id;
    const release = begin();
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/nav-sessions/${encodeURIComponent(sid)}/move`,
        {
          artifact_version: identity.artifact_version,
          reference_revision: identity.reference_revision,
          advance_mm: advanceMm,
          rotate_deg: rotateDeg,
        },
        "POST",
      );
      const parsed = parseLumenSessionResponse(raw, identity, sid);
      if (live.current !== owned) return;
      applySessionEnvelope(owned, parsed);
    } catch (failure) {
      if (live.current === owned) {
        handleCommandError(failure, "command");
      }
    } finally {
      release();
    }
  }

  async function sendView(laoDeg: number, craDeg: number, fieldMm: number | null) {
    if (!currentSession || !sessionLive) return;
    if (
      !Number.isFinite(laoDeg) ||
      laoDeg < MIN_LAO_DEG ||
      laoDeg > MAX_LAO_DEG ||
      !Number.isFinite(craDeg) ||
      craDeg < MIN_CRA_DEG ||
      craDeg > MAX_CRA_DEG ||
      (fieldMm !== null &&
        (!Number.isFinite(fieldMm) ||
          fieldMm < MIN_FIELD_MM ||
          fieldMm > MAX_FIELD_MM))
    ) {
      setError(
        `C-arm view must stay within LAO [${MIN_LAO_DEG}, ${MAX_LAO_DEG}], CRA [${MIN_CRA_DEG}, ${MAX_CRA_DEG}], and FOV [${MIN_FIELD_MM}, ${MAX_FIELD_MM}] mm.`,
      );
      return;
    }
    const owned = key;
    const sid = currentSession.session_id;
    const release = begin();
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/nav-sessions/${encodeURIComponent(sid)}/view`,
        {
          artifact_version: identity.artifact_version,
          reference_revision: identity.reference_revision,
          lao_deg: laoDeg,
          cra_deg: craDeg,
          field_mm: fieldMm,
        },
        "POST",
      );
      const parsed = parseLumenSessionResponse(raw, identity, sid);
      if (live.current !== owned) return;
      applySessionEnvelope(owned, parsed);
    } catch (failure) {
      if (live.current === owned) {
        handleCommandError(failure, "command");
      }
    } finally {
      release();
    }
  }

  async function sendFinish(reached: boolean) {
    if (!currentSession || !sessionLive) return;
    const owned = key;
    const sid = currentSession.session_id;
    const release = begin();
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/nav-sessions/${encodeURIComponent(sid)}/finish`,
        {
          artifact_version: identity.artifact_version,
          reference_revision: identity.reference_revision,
          reached,
        },
        "POST",
      );
      const parsed = parseLumenSessionResponse(raw, identity, sid);
      if (live.current !== owned) return;
      applySessionEnvelope(owned, parsed);
    } catch (failure) {
      if (live.current === owned) {
        handleCommandError(failure, "command");
      }
    } finally {
      release();
    }
  }

  async function closeActiveSession() {
    if (!currentSession || !sessionLive) return;
    const owned = key;
    const sid = currentSession.session_id;
    const release = begin();
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/nav-sessions/${encodeURIComponent(sid)}`,
        undefined,
        "DELETE",
      );
      parseLumenSessionClose(raw, identity.case_id, sid);
      if (live.current !== owned) return;
      activeSessionRef.current = null;
      setSession((prev) =>
        prev && prev.key === owned
          ? { ...prev, data: { ...prev.data, active: false } }
          : null,
      );
    } catch (failure) {
      if (live.current === owned) {
        handleCommandError(failure, "command");
      }
    } finally {
      release();
    }
  }

  function applyCustomMove() {
    const advTrim = advanceText.trim();
    const rotTrim = rotateText.trim();
    const adv = advTrim === "" ? Number.NaN : Number(advTrim);
    const rot = rotTrim === "" ? Number.NaN : Number(rotTrim);
    void sendMove(adv, rot);
  }

  function applyCustomView() {
    const laoTrim = laoText.trim();
    const craTrim = craText.trim();
    const lao = laoTrim === "" ? Number.NaN : Number(laoTrim);
    const cra = craTrim === "" ? Number.NaN : Number(craTrim);
    const fldTrim = fieldText.trim();
    const fld = fldTrim ? Number(fldTrim) : null;
    void sendView(lao, cra, fld);
  }

  const statusTag = !currentSession
    ? "ready"
    : sessionLive
      ? `live (step ${activeState!.step}/${activeState!.max_steps})`
      : activeState?.reached
        ? "reached target"
        : activeState?.false_claim
          ? "false claim"
          : activeState?.diverged
            ? "diverged"
            : "closed";

  const setupDisabled = controlsDisabled || sessionLive;

  return (
    <section
      className="planning-section"
      id="lumen-interactive-nav"
      aria-label="Lumen interactive navigation"
    >
      <h3>
        Lumen interactive navigation <small>{statusTag}</small>
      </h3>
      <p className="muted small">
        Drive a simulated distal guidewire interactively over the accepted
        vessel tree with live contrast road-map fluoroscopy and zero-step C-arm
        angulation. Non-clinical, uncalibrated simulation diagnostics only.
      </p>

      <div className="point-readout mono">
        Target: {formatPoint(targetRas)}
        <br />
        Entry: {entryRas ? formatPoint(entryRas) : "Auto caudal inlet"}
      </div>

      <div className="point-row">
        <button
          type="button"
          disabled={setupDisabled || !cursor}
          onClick={() => {
            if (!cursor) return;
            setTargetRas([...cursor] as Vec3);
          }}
        >
          Set interactive target from crosshair
        </button>
        {worksheetTarget && (
          <button
            type="button"
            disabled={setupDisabled}
            onClick={() => setTargetRas(worksheetTarget)}
          >
            Use worksheet target
          </button>
        )}
        <button
          type="button"
          disabled={setupDisabled}
          onClick={() => void copyFromPhase1Routes()}
        >
          Copy from access routes
        </button>
      </div>

      <div className="point-row">
        <button
          type="button"
          disabled={setupDisabled || !cursor}
          onClick={() => {
            if (!cursor) return;
            setEntryRas([...cursor] as Vec3);
          }}
        >
          Set interactive entry from crosshair
        </button>
        {entryRas && (
          <button
            type="button"
            disabled={setupDisabled}
            onClick={() => setEntryRas(null)}
          >
            Use auto caudal
          </button>
        )}
      </div>

      <div className="point-row">
        <label>
          Wire preset
          <select
            aria-label="Interactive wire preset"
            disabled={setupDisabled}
            value={wire}
            onChange={(e) => setWire(e.target.value as LumenWirePreset)}
          >
            {WIRE_PRESETS.map((preset) => (
              <option key={preset} value={preset}>
                {preset === "auto"
                  ? "Auto (vessel caliber)"
                  : preset === "micro"
                    ? "Microwire (0.4 mm)"
                    : "0.035 in wire (0.9 mm)"}
              </option>
            ))}
          </select>
        </label>
        <label>
          Guide radius (mm, blank = auto)
          <input
            aria-label="Interactive guide catheter radius (mm)"
            type="number"
            min={MIN_GUIDE_RADIUS_MM}
            max={MAX_GUIDE_RADIUS_MM}
            step={0.5}
            placeholder="auto"
            disabled={setupDisabled}
            value={guideRadiusText}
            onChange={(e) => setGuideRadiusText(e.target.value)}
          />
        </label>
        <label>
          Max steps
          <input
            aria-label="Interactive max steps"
            type="number"
            min={MIN_SESSION_MAX_STEPS}
            max={MAX_SESSION_MAX_STEPS}
            step={10}
            disabled={setupDisabled}
            value={maxStepsText}
            onChange={(e) => setMaxStepsText(e.target.value)}
          />
        </label>
      </div>

      <div className="point-row">
        <button
          type="button"
          disabled={setupDisabled || !targetRas}
          onClick={() => void startSession()}
        >
          {localBusy && !sessionLive
            ? "Starting interactive session..."
            : "Start interactive session"}
        </button>
        {sessionLive && (
          <button
            type="button"
            disabled={controlsDisabled}
            onClick={() => void closeActiveSession()}
          >
            Close session
          </button>
        )}
      </div>

      {error && <p role="alert">{error}</p>}

      {currentSession && activeState && (
        <div className="lumen-interactive-cockpit">
          {activeState.done && (
            <p className="point-readout" role="status">
              {activeState.reached
                ? "Simulator confirmed tip reached target."
                : activeState.false_claim
                  ? "False claim: operator claimed target reached, but simulator confirmed tip had not reached target."
                  : activeState.diverged
                    ? "Simulation diverged; interactive attempt ended."
                    : `Interactive attempt ended (${activeState.ended_by ?? "stopped"}).`}
            </p>
          )}

          <figure>
            {activeState.fluoro_png_base64 ? (
              <img
                src={`data:image/png;base64,${activeState.fluoro_png_base64}`}
                alt={`Simulated road-map fluoroscopy at ${activeState.view.angle_label}`}
                width={320}
                height={320}
                style={{
                  maxWidth: "100%",
                  height: "auto",
                  borderRadius: 4,
                  background: "#111",
                  display: "block",
                }}
              />
            ) : (
              <p className="muted small">
                Fluoroscopy frame unavailable because the solver diverged.
              </p>
            )}
            <figcaption className="muted small mono">
              {activeState.view.angle_label} ·{" "}
              {activeState.view.field_mm.toFixed(0)} mm field ·{" "}
              {activeState.last_message}
            </figcaption>
          </figure>

          <div
            className="point-readout mono"
            aria-label="Interactive session telemetry"
          >
            Step {activeState.step} / {activeState.max_steps} · Progress{" "}
            {(activeState.progress * 100).toFixed(0)}% · Left{" "}
            {activeState.left_mm.toFixed(1)} mm · Fed{" "}
            {activeState.wire_fed_mm.toFixed(1)} mm ·{" "}
            {activeState.off_route ? "OFF ROUTE" : "on route"}
            <br />
            Wall {activeState.wall_n.toFixed(3)} N (peak{" "}
            {activeState.peak_wall_force_n.toFixed(3)} N) · Overlap{" "}
            {activeState.overlap_mm.toFixed(3)} mm (max{" "}
            {activeState.max_overlap_mm.toFixed(3)} mm) · Bend{" "}
            {activeState.bend_r_mm !== null
              ? `${activeState.bend_r_mm.toFixed(1)} mm`
              : "straight"}
            {activeState.tightest_bend_mm !== null
              ? ` (min ${activeState.tightest_bend_mm.toFixed(1)} mm)`
              : ""}
            <br />
            Hub {activeState.hub_deg.toFixed(1)} deg · Tip{" "}
            {activeState.tip_deg.toFixed(1)} deg · Lag{" "}
            {activeState.torque_lag_deg.toFixed(1)} deg (max{" "}
            {activeState.max_torque_lag_deg.toFixed(1)} deg)
            <br />
            Wire: {activeState.wire_resolved} (r=
            {activeState.device_radius_mm.toFixed(2)} mm,{" "}
            {activeState.wire_nodes} nodes) · Guide: {activeState.guide_mode}
            {activeState.guide_radius_mm !== null
              ? ` (${activeState.guide_radius_mm.toFixed(1)} mm)`
              : " (none)"}{" "}
            · Wall fit p50/p95: {activeState.wall_error_mm.median_mm.toFixed(2)}{" "}
            / {activeState.wall_error_mm.p95_mm.toFixed(2)} mm
            {activeState.tree_cache_hit ? " (cached tree)" : ""}
          </div>

          <div className="point-row">
            <button
              type="button"
              disabled={controlsDisabled}
              onClick={() => onFocus?.(activeState.tip_ras)}
            >
              Focus crosshair on tip
            </button>
            <label>
              <input
                type="checkbox"
                checked={overlayInCArm}
                disabled={controlsDisabled}
                onChange={(e) => setOverlayInCArm(e.target.checked)}
              />
              Overlay live wire in C-arm Studio
            </label>
          </div>

          {sessionLive && (
            <>
              <div className="point-row" aria-label="Quick wire push and pull">
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendMove(-5, 0)}
                >
                  Pull 5 mm
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendMove(-2, 0)}
                >
                  Pull 2 mm
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendMove(2, 0)}
                >
                  Push 2 mm
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendMove(5, 0)}
                >
                  Push 5 mm
                </button>
              </div>

              <div className="point-row" aria-label="Quick wire hub rotation">
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendMove(0, -90)}
                >
                  Turn -90 deg
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendMove(0, -30)}
                >
                  Turn -30 deg
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendMove(0, 30)}
                >
                  Turn +30 deg
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendMove(0, 90)}
                >
                  Turn +90 deg
                </button>
              </div>

              <div className="point-row">
                <label>
                  Advance (mm)
                  <input
                    aria-label="Interactive advance (mm)"
                    type="number"
                    min={-MAX_ADVANCE_MM}
                    max={MAX_ADVANCE_MM}
                    step={1}
                    disabled={controlsDisabled}
                    value={advanceText}
                    onChange={(e) => setAdvanceText(e.target.value)}
                  />
                </label>
                <label>
                  Rotate (deg)
                  <input
                    aria-label="Interactive rotate (deg)"
                    type="number"
                    min={-MAX_ROTATE_DEG}
                    max={MAX_ROTATE_DEG}
                    step={15}
                    disabled={controlsDisabled}
                    value={rotateText}
                    onChange={(e) => setRotateText(e.target.value)}
                  />
                </label>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={applyCustomMove}
                >
                  Apply move
                </button>
              </div>

              <div className="point-row" aria-label="Interactive C-arm presets">
                {VIEW_PRESETS.map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    disabled={controlsDisabled}
                    onClick={() => void sendView(preset.lao, preset.cra, null)}
                  >
                    {preset.label}
                  </button>
                ))}
              </div>

              <div className="point-row">
                <label>
                  LAO/RAO (deg)
                  <input
                    aria-label="Interactive C-arm LAO/RAO (deg)"
                    type="number"
                    min={MIN_LAO_DEG}
                    max={MAX_LAO_DEG}
                    step={5}
                    disabled={controlsDisabled}
                    value={laoText}
                    onChange={(e) => setLaoText(e.target.value)}
                  />
                </label>
                <label>
                  CRA/CAU (deg)
                  <input
                    aria-label="Interactive C-arm CRA/CAU (deg)"
                    type="number"
                    min={MIN_CRA_DEG}
                    max={MAX_CRA_DEG}
                    step={5}
                    disabled={controlsDisabled}
                    value={craText}
                    onChange={(e) => setCraText(e.target.value)}
                  />
                </label>
                <label>
                  Field (mm)
                  <input
                    aria-label="Interactive C-arm field (mm)"
                    type="number"
                    min={MIN_FIELD_MM}
                    max={MAX_FIELD_MM}
                    step={10}
                    disabled={controlsDisabled}
                    value={fieldText}
                    onChange={(e) => setFieldText(e.target.value)}
                  />
                </label>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={applyCustomView}
                >
                  Apply C-arm view
                </button>
              </div>

              <div className="point-row">
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendFinish(true)}
                >
                  Finish: reached target
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() => void sendFinish(false)}
                >
                  Finish: stop attempt
                </button>
              </div>
            </>
          )}

          <details>
            <summary className="muted small">
              Simulation modeling scope and limitations
            </summary>
            <ul className="muted small">
              {activeState.physics_disclosure.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ul>
          </details>
        </div>
      )}
    </section>
  );
}
