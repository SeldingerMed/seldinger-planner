/** Lumen Phase 2 automated pre-op navigation replay panel.
 *
 * Calls GET/POST /api/cases/{case_id}/lumen/nav-replay against the current
 * accepted vessel mask, renders outcome telemetry and modeling disclosures,
 * provides a scrubbable play/pause replay player with clickable peak wall-force,
 * tightest-bend, and stall hotspots, and optionally projects the active wire
 * frame into C-arm Studio's simulated fluoro preview.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  RevisionConflictError,
  WorkspaceRequestError,
  type CaseState,
} from "./api";
import { parseLumenAccessRoutes } from "./lumenRoutes";
import {
  DEFAULT_REPLAY_STEPS,
  MAX_GUIDE_RADIUS_MM,
  MAX_REPLAY_STEPS,
  MIN_GUIDE_RADIUS_MM,
  MIN_REPLAY_STEPS,
  parseLumenNavReplay,
  WIRE_PRESETS,
  type LumenNavReplayEnvelope,
  type LumenReplayCArmOverlay,
  type LumenWirePreset,
} from "./lumenReplay";
import type { Vec3 } from "./obliqueSlice";
import { stable, type Identity } from "./territoryWorkflow";

type Props = {
  caseState: Pick<
    CaseState,
    "case_id" | "image_sha256" | "artifact_version" | "spatial_units" | "aneurysm_plan"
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

const PLAYBACK_MS = 120;

export default function LumenReplayPanel({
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

  const [envelope, setEnvelope] = useState<{
    key: string;
    data: LumenNavReplayEnvelope;
  } | null>(null);
  const [targetRas, setTargetRas] = useState<Vec3 | null>(null);
  const [entryRas, setEntryRas] = useState<Vec3 | null>(null);
  const [wire, setWire] = useState<LumenWirePreset>("auto");
  const [guideRadiusText, setGuideRadiusText] = useState("");
  const [maxStepsText, setMaxStepsText] = useState(String(DEFAULT_REPLAY_STEPS));
  const [frameIndex, setFrameIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [overlayInCArm, setOverlayInCArm] = useState(false);
  const [localBusy, setLocalBusy] = useState(false);
  const [error, setError] = useState("");
  const userEdited = useRef(false);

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

  const load = useCallback(async () => {
    if (!key) return;
    const owned = key;
    const release = begin();
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/nav-replay`,
      );
      if (live.current !== owned) return;
      const parsed = parseLumenNavReplay(raw, identity);
      setEnvelope({ key: owned, data: parsed });
      if (parsed.current.status === "current" && !userEdited.current) {
        setTargetRas([...parsed.current.parameters.target_ras] as Vec3);
        setEntryRas(
          parsed.current.parameters.entry_ras
            ? ([...parsed.current.parameters.entry_ras] as Vec3)
            : null,
        );
        setWire(parsed.current.parameters.wire);
        setGuideRadiusText(
          parsed.current.parameters.guide_radius_mm !== null
            ? String(parsed.current.parameters.guide_radius_mm)
            : "",
        );
        setMaxStepsText(String(parsed.current.parameters.max_steps));
        setFrameIndex(0);
        setPlaying(false);
      }
    } catch (failure) {
      if (live.current === owned) {
        setEnvelope(null);
        if (failure instanceof WorkspaceRequestError && failure.status === 503) {
          setError(
            "Saved Lumen navigation replay could not be verified. Re-run or reload the case.",
          );
        } else if (failure instanceof RevisionConflictError) {
          setError(
            "Lumen navigation replay changed while reading. Reload the case and re-run if needed.",
          );
        } else {
          setError("Saved Lumen navigation replay could not be loaded.");
        }
      }
    } finally {
      release();
    }
  }, [key]);

  useEffect(() => {
    live.current = key;
    userEdited.current = false;
    setEnvelope(null);
    setError("");
    setTargetRas(null);
    setEntryRas(null);
    setWire("auto");
    setGuideRadiusText("");
    setMaxStepsText(String(DEFAULT_REPLAY_STEPS));
    setFrameIndex(0);
    setPlaying(false);
    setOverlayInCArm(false);
    callbacks.current.onOverlayCArm?.(null);
    void load();
    return () => {
      live.current = "";
      callbacks.current.onOverlayCArm?.(null);
    };
  }, [load]);

  const currentData = envelope?.key === key ? envelope.data.current : null;
  const activeResult =
    currentData?.status === "current" ? currentData.result : null;
  const frameCount = activeResult?.frames.length ?? 0;
  const safeFrameIndex =
    frameCount > 0 ? Math.max(0, Math.min(frameCount - 1, frameIndex)) : 0;
  const activeFrame =
    activeResult && frameCount > 0 ? activeResult.frames[safeFrameIndex] : null;
  const controlsDisabled = disabled || localBusy;

  useEffect(() => {
    if (controlsDisabled) setPlaying(false);
  }, [controlsDisabled]);

  useEffect(() => {
    if (!playing || !activeResult || frameCount <= 1 || controlsDisabled) {
      return;
    }
    const timer = setInterval(() => {
      setFrameIndex((prev) => {
        if (prev >= frameCount - 1) {
          setPlaying(false);
          return frameCount - 1;
        }
        return prev + 1;
      });
    }, PLAYBACK_MS);
    return () => clearInterval(timer);
  }, [playing, activeResult, frameCount, controlsDisabled]);

  useEffect(() => {
    if (!overlayInCArm || !activeFrame || !key) {
      callbacks.current.onOverlayCArm?.(null);
      return;
    }
    callbacks.current.onOverlayCArm?.({
      identityKey: key,
      step: activeFrame.step,
      wire: activeFrame.nodes_ras,
      wallN: activeFrame.wall_n,
      offRoute: activeFrame.off_route,
    });
  }, [overlayInCArm, activeFrame, key]);

  if (!allowed) return null;

  const worksheetTarget =
    caseState.aneurysm_plan?.focus_ras &&
    caseState.aneurysm_plan.focus_ras.length === 3
      ? ([...caseState.aneurysm_plan.focus_ras] as Vec3)
      : null;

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
        setError("Compute current Lumen access routes first to copy their target and entry.");
        return;
      }
      userEdited.current = true;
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
        setError("Case or access routes changed while reading. Reload the case and retry.");
      } else {
        setError("Current Lumen access routes could not be loaded to copy anchors.");
      }
    } finally {
      release();
    }
  }

  async function runReplay() {
    if (!targetRas) {
      setError("Set a lesion target from the crosshair, worksheet, or Phase 1 routes first.");
      return;
    }
    let guideRadius: number | null = null;
    if (guideRadiusText.trim() !== "") {
      const parsed = Number(guideRadiusText.trim());
      if (
        !Number.isFinite(parsed) ||
        parsed < MIN_GUIDE_RADIUS_MM ||
        parsed > MAX_GUIDE_RADIUS_MM
      ) {
        setError(
          `Guide catheter radius must be between ${MIN_GUIDE_RADIUS_MM} and ${MAX_GUIDE_RADIUS_MM} mm, or blank for auto.`,
        );
        return;
      }
      guideRadius = parsed;
    }
    const maxSteps = Number(maxStepsText.trim());
    if (
      !Number.isInteger(maxSteps) ||
      maxSteps < MIN_REPLAY_STEPS ||
      maxSteps > MAX_REPLAY_STEPS
    ) {
      setError(
        `Step budget must be a whole number between ${MIN_REPLAY_STEPS} and ${MAX_REPLAY_STEPS}.`,
      );
      return;
    }
    if (
      entryRas &&
      entryRas[0] === targetRas[0] &&
      entryRas[1] === targetRas[1] &&
      entryRas[2] === targetRas[2]
    ) {
      setError("Access entry and lesion target must be distinct points.");
      return;
    }

    const owned = key;
    const release = begin();
    setPlaying(false);
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/nav-replay`,
        {
          artifact_version: identity.artifact_version,
          reference_revision: identity.reference_revision,
          parameters: {
            target_ras: targetRas,
            entry_ras: entryRas,
            wire,
            guide_radius_mm: guideRadius,
            max_steps: maxSteps,
          },
        },
      );
      if (live.current !== owned) return;
      const parsed = parseLumenNavReplay(raw, identity);
      setEnvelope({ key: owned, data: parsed });
      setFrameIndex(0);
    } catch (failure) {
      if (live.current !== owned) return;
      if (failure instanceof RevisionConflictError) {
        setError(
          "Accept a current millimeter vessel mask first, or reload if the case changed.",
        );
      } else if (failure instanceof WorkspaceRequestError) {
        if (failure.status === 422) {
          setError(
            "Target or entry anchor lies outside the native source grid or has invalid parameters.",
          );
        } else if (failure.status === 429) {
          setError(
            "Another native computation is running. Retry once it finishes.",
          );
        } else {
          setError(
            "Lumen navigation replay failed. Verify .runtime/lumen-solver-runtime is installed and the vessel mask has a connected route of at least 9 mm.",
          );
        }
      } else {
        setError("Lumen navigation replay could not be verified.");
      }
    } finally {
      release();
    }
  }

  function jumpToStep(step: number, focusPoint?: Vec3) {
    if (!activeResult) return;
    setPlaying(false);
    const idx = activeResult.frames.findIndex((f) => f.step === step);
    if (idx >= 0) setFrameIndex(idx);
    if (focusPoint) onFocus?.(focusPoint);
  }

  const outcomeLabel = activeResult
    ? activeResult.outcome.diverged
      ? "diverged"
      : activeResult.outcome.reached
        ? "reached target"
        : "incomplete"
    : "";

  return (
    <section
      className="planning-section"
      id="lumen-nav-replay"
      aria-label="Lumen navigation replay"
    >
      <h3>
        Lumen navigation replay{" "}
        <small>
          {currentData?.status === "current"
            ? outcomeLabel
            : currentData?.status === "stale"
              ? "stale"
              : "ready"}
        </small>
      </h3>
      <p className="muted small">
        Runs Lumen&apos;s CPU Newton/Warp wire solver with FollowPolicy on the
        accepted vessel tree to surface wall-load, tight-bend, and stall
        hotspots. Model-referenced simulation diagnostics only, not clinically
        validated injury thresholds or device recommendations.
      </p>

      <div className="point-readout mono">
        Target: {formatPoint(targetRas)}
        <br />
        Entry: {entryRas ? formatPoint(entryRas) : "Auto caudal inlet"}
      </div>

      <div className="point-row">
        <button
          type="button"
          disabled={controlsDisabled || !cursor}
          onClick={() => {
            if (!cursor) return;
            userEdited.current = true;
            setTargetRas([...cursor] as Vec3);
          }}
        >
          Set target from crosshair
        </button>
        {worksheetTarget && (
          <button
            type="button"
            disabled={controlsDisabled}
            onClick={() => {
              userEdited.current = true;
              setTargetRas(worksheetTarget);
            }}
          >
            Use worksheet target
          </button>
        )}
        <button
          type="button"
          disabled={controlsDisabled}
          onClick={() => void copyFromPhase1Routes()}
        >
          Copy from access routes
        </button>
      </div>

      <div className="point-row">
        <button
          type="button"
          disabled={controlsDisabled || !cursor}
          onClick={() => {
            if (!cursor) return;
            userEdited.current = true;
            setEntryRas([...cursor] as Vec3);
          }}
        >
          Set entry from crosshair
        </button>
        {entryRas && (
          <button
            type="button"
            disabled={controlsDisabled}
            onClick={() => {
              userEdited.current = true;
              setEntryRas(null);
            }}
          >
            Use auto caudal
          </button>
        )}
      </div>

      <div className="point-row">
        <label>
          Wire preset
          <select
            aria-label="Replay wire preset"
            disabled={controlsDisabled}
            value={wire}
            onChange={(e) => {
              userEdited.current = true;
              setWire(e.target.value as LumenWirePreset);
            }}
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
            aria-label="Replay guide catheter radius (mm)"
            type="number"
            min={MIN_GUIDE_RADIUS_MM}
            max={MAX_GUIDE_RADIUS_MM}
            step={0.5}
            placeholder="auto"
            disabled={controlsDisabled}
            value={guideRadiusText}
            onChange={(e) => {
              userEdited.current = true;
              setGuideRadiusText(e.target.value);
            }}
          />
        </label>
        <label>
          Max steps
          <input
            aria-label="Replay max steps"
            type="number"
            min={MIN_REPLAY_STEPS}
            max={MAX_REPLAY_STEPS}
            step={10}
            disabled={controlsDisabled}
            value={maxStepsText}
            onChange={(e) => {
              userEdited.current = true;
              setMaxStepsText(e.target.value);
            }}
          />
        </label>
      </div>

      <div className="point-row">
        <button
          type="button"
          disabled={controlsDisabled || !targetRas}
          onClick={() => void runReplay()}
        >
          {localBusy ? "Running navigation rehearsal..." : "Run navigation rehearsal"}
        </button>
      </div>

      {currentData?.status === "stale" && (
        <p className="muted small" role="status">
          Previous navigation replay is stale because the accepted vessel mask
          or case revision changed. Re-run rehearsal to refresh.
        </p>
      )}
      {error && <p role="alert">{error}</p>}

      {activeResult && activeFrame && (
        <div className="lumen-replay-results">
          <div className="point-readout mono">
            Outcome: {outcomeLabel} ({activeResult.outcome.steps} /{" "}
            {activeResult.max_steps} steps, {activeResult.outcome.left_mm.toFixed(1)}{" "}
            mm left)
            <br />
            Wire: {activeResult.wire_resolved} (r=
            {activeResult.device_radius_mm.toFixed(2)} mm,{" "}
            {activeResult.wire_nodes} nodes) · Guide: {activeResult.guide_mode}
            {activeResult.guide_radius_mm !== null
              ? ` (${activeResult.guide_radius_mm.toFixed(1)} mm)`
              : " (none)"}
            <br />
            Peak wall force: {activeResult.outcome.peak_wall_force_n.toFixed(3)}{" "}
            N · Tightest bend:{" "}
            {activeResult.outcome.tightest_bend_mm !== null
              ? `${activeResult.outcome.tightest_bend_mm.toFixed(1)} mm`
              : "straight"}{" "}
            · Max torque lag: {activeResult.outcome.max_torque_lag_deg.toFixed(1)}{" "}
            deg
            <br />
            Stalls: {activeResult.outcome.stall_count} · Off-route steps:{" "}
            {activeResult.outcome.off_route_steps} · Wall fit p50/p95:{" "}
            {activeResult.wall_error_mm.median_mm.toFixed(2)} /{" "}
            {activeResult.wall_error_mm.p95_mm.toFixed(2)} mm
            {activeResult.tree_cache_hit ? " (cached tree)" : ""}
          </div>

          <div className="point-row">
            <button
              type="button"
              disabled={controlsDisabled || frameCount <= 1}
              onClick={() => {
                if (playing) {
                  setPlaying(false);
                } else {
                  if (safeFrameIndex >= frameCount - 1) setFrameIndex(0);
                  setPlaying(true);
                }
              }}
            >
              {playing ? "Pause" : "Play"}
            </button>
            <button
              type="button"
              disabled={controlsDisabled || safeFrameIndex <= 0}
              onClick={() => {
                setPlaying(false);
                setFrameIndex((i) => Math.max(0, i - 1));
              }}
            >
              Step -1
            </button>
            <button
              type="button"
              disabled={controlsDisabled || safeFrameIndex >= frameCount - 1}
              onClick={() => {
                setPlaying(false);
                setFrameIndex((i) => Math.min(frameCount - 1, i + 1));
              }}
            >
              Step +1
            </button>
            <label>
              <input
                type="checkbox"
                checked={overlayInCArm}
                disabled={controlsDisabled}
                onChange={(e) => setOverlayInCArm(e.target.checked)}
              />
              Overlay wire in C-arm Studio
            </label>
          </div>

          <label>
            Frame step {activeFrame.step} / {activeResult.outcome.steps}
            <input
              type="range"
              aria-label="Replay frame scrubber"
              min={0}
              max={Math.max(0, frameCount - 1)}
              step={1}
              disabled={controlsDisabled || frameCount <= 1}
              value={safeFrameIndex}
              onChange={(e) => {
                setPlaying(false);
                setFrameIndex(Number(e.target.value));
              }}
            />
          </label>

          <div className="point-readout mono" aria-label="Active replay frame telemetry">
            Step {activeFrame.step} · Left {activeFrame.left_mm.toFixed(1)} mm ·
            Wall {activeFrame.wall_n.toFixed(3)} N · Bend{" "}
            {activeFrame.bend_r_mm !== null
              ? `${activeFrame.bend_r_mm.toFixed(1)} mm`
              : "straight"}
            <br />
            Hub {activeFrame.hub_deg.toFixed(1)} deg · Tip{" "}
            {activeFrame.tip_deg.toFixed(1)} deg · Lag{" "}
            {activeFrame.torque_lag_deg.toFixed(1)} deg ·{" "}
            {activeFrame.off_route ? "OFF ROUTE" : "on route"}
          </div>

          <div className="point-row">
            {activeResult.hotspots.peak_wall_force && (
              <button
                type="button"
                disabled={controlsDisabled}
                onClick={() =>
                  jumpToStep(
                    activeResult.hotspots.peak_wall_force!.step,
                    activeResult.hotspots.peak_wall_force!.point_ras,
                  )
                }
              >
                Peak wall force (step{" "}
                {activeResult.hotspots.peak_wall_force.step},{" "}
                {activeResult.hotspots.peak_wall_force.wall_n.toFixed(3)} N)
              </button>
            )}
            {activeResult.hotspots.tightest_bend && (
              <button
                type="button"
                disabled={controlsDisabled}
                onClick={() =>
                  jumpToStep(
                    activeResult.hotspots.tightest_bend!.step,
                    activeResult.hotspots.tightest_bend!.point_ras,
                  )
                }
              >
                Tightest bend (step {activeResult.hotspots.tightest_bend.step},{" "}
                {activeResult.hotspots.tightest_bend.bend_r_mm.toFixed(1)} mm)
              </button>
            )}
            {activeResult.hotspots.stalls.map((stall, idx) => (
              <button
                key={stall.step}
                type="button"
                disabled={controlsDisabled}
                onClick={() => jumpToStep(stall.step, stall.point_ras)}
              >
                Stall #{idx + 1} (step {stall.step},{" "}
                {stall.reason === "off_route" ? "off route" : "pullback"})
              </button>
            ))}
          </div>

          <details>
            <summary className="muted small">
              Simulation modeling scope and limitations
            </summary>
            <ul className="muted small">
              {activeResult.physics_disclosure.map((item, idx) => (
                <li key={idx}>{item}</li>
              ))}
            </ul>
          </details>
        </div>
      )}
    </section>
  );
}
