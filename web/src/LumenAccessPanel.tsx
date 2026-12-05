/** Lumen Phase 1 access-route ranking panel.
 *
 * Calls GET/POST /api/cases/{case_id}/lumen/access-routes against the current
 * accepted vessel mask, ranks candidate geometric access paths to an
 * operator-marked lesion target, jumps NiiVue crosshairs to narrowest pinch /
 * tightest bend / bifurcation / guide-parking hotspots, and hands off a chosen
 * route and working view to C-arm Studio on explicit operator action.
 */
import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  RevisionConflictError,
  WorkspaceRequestError,
  type CaseState,
} from "./api";
import {
  buildCArmHandoff,
  MAX_CANDIDATE_ROUTES,
  MAX_GUIDE_RADIUS_MM,
  MIN_GUIDE_RADIUS_MM,
  parseLumenAccessRoutes,
  type LumenAccessRoute,
  type LumenAccessRoutesEnvelope,
  type LumenRouteHandoff,
} from "./lumenRoutes";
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
  onSendToCArm?: (handoff: LumenRouteHandoff) => void;
  onBusy?: (busy: boolean) => void;
};

const formatPoint = (point: Vec3 | null) =>
  point ? `${point.map((v) => v.toFixed(1)).join(", ")} mm` : "Not set";

export default function LumenAccessPanel({
  caseState,
  binding,
  cursor,
  disabled = false,
  onFocus,
  onSendToCArm,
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
  const callbacks = useRef({ onBusy });
  callbacks.current = { onBusy };

  const [envelope, setEnvelope] = useState<{
    key: string;
    data: LumenAccessRoutesEnvelope;
  } | null>(null);
  const [selectedRank, setSelectedRank] = useState(1);
  const [targetRas, setTargetRas] = useState<Vec3 | null>(null);
  const [entryRas, setEntryRas] = useState<Vec3 | null>(null);
  const [guideRadiusText, setGuideRadiusText] = useState("");
  const [maxRoutes, setMaxRoutes] = useState(3);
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
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/access-routes`,
      );
      if (live.current !== owned) return;
      const parsed = parseLumenAccessRoutes(raw, identity);
      setEnvelope({ key: owned, data: parsed });
      if (parsed.current.status === "current" && !userEdited.current) {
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
        setMaxRoutes(parsed.current.parameters.max_routes);
        setSelectedRank(1);
      }
    } catch (failure) {
      if (live.current === owned) {
        setEnvelope(null);
        if (failure instanceof WorkspaceRequestError && failure.status === 503) {
          setError(
            "Saved Lumen access routes could not be verified. Recompute or reload the case.",
          );
        } else if (failure instanceof RevisionConflictError) {
          setError(
            "Lumen access-route evidence changed while reading. Reload the case and recompute if needed.",
          );
        } else {
          setError("Saved Lumen access routes could not be loaded.");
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
    setSelectedRank(1);
    setTargetRas(null);
    setEntryRas(null);
    setGuideRadiusText("");
    setMaxRoutes(3);
    void load();
    return () => {
      live.current = "";
    };
  }, [load]);

  if (!allowed) return null;

  const currentData = envelope?.key === key ? envelope.data.current : null;
  const worksheetTarget =
    caseState.aneurysm_plan?.focus_ras &&
    caseState.aneurysm_plan.focus_ras.length === 3
      ? ([...caseState.aneurysm_plan.focus_ras] as Vec3)
      : null;

  async function compute() {
    if (!targetRas) {
      setError("Set a lesion target from the crosshair or worksheet first.");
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
    setError("");
    try {
      const raw = await api<unknown>(
        `/cases/${encodeURIComponent(identity.case_id)}/lumen/access-routes`,
        {
          artifact_version: identity.artifact_version,
          reference_revision: identity.reference_revision,
          parameters: {
            target_ras: targetRas,
            entry_ras: entryRas,
            guide_radius_mm: guideRadius,
            max_routes: maxRoutes,
          },
        },
      );
      if (live.current !== owned) return;
      const parsed = parseLumenAccessRoutes(raw, identity);
      setEnvelope({ key: owned, data: parsed });
      setSelectedRank(1);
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
            "Lumen access-route computation failed. Verify the isolated Lumen runtime is installed and the vessel mask is connected.",
          );
        }
      } else {
        setError("Lumen access-route computation could not be verified.");
      }
    } finally {
      release();
    }
  }

  const controlsDisabled = disabled || localBusy;
  const activeResult =
    currentData?.status === "current" ? currentData.result : null;
  const selectedRoute: LumenAccessRoute | null = activeResult
    ? (activeResult.routes.find((r) => r.rank === selectedRank) ??
      activeResult.routes[0] ??
      null)
    : null;

  return (
    <section
      className="planning-section"
      id="lumen-access-routes"
      aria-label="Lumen access routes"
    >
      <h3>
        Lumen access routes{" "}
        <small>
          {currentData?.status === "current"
            ? `${activeResult?.routes.length ?? 0} ranked`
            : currentData?.status === "stale"
              ? "stale"
              : "ready"}
        </small>
      </h3>
      <p className="muted small">
        Extracts a branching vascular tree from the accepted vessel mask and
        ranks candidate geometric paths to the lesion target. Geometric
        pre-procedural diagnostics only, not clinically validated vessel
        measurements or device compatibility.
      </p>

      <div className="point-readout mono">
        Target: {formatPoint(targetRas)}
        <br />
        Entry: {entryRas ? formatPoint(entryRas) : "Auto caudal inlets"}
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
            Use auto caudal entry
          </button>
        )}
      </div>

      <div className="native-view-controls">
        <label>
          Guide catheter min radius (mm, optional)
          <input
            aria-label="Guide catheter min radius (mm)"
            type="text"
            inputMode="decimal"
            placeholder="auto (2.5 / 5.0)"
            disabled={controlsDisabled}
            value={guideRadiusText}
            onChange={(e) => {
              userEdited.current = true;
              setGuideRadiusText(e.target.value);
            }}
          />
        </label>
        <label>
          Candidate routes
          <select
            aria-label="Candidate routes"
            disabled={controlsDisabled}
            value={maxRoutes}
            onChange={(e) => {
              userEdited.current = true;
              setMaxRoutes(Number(e.target.value));
            }}
          >
            {Array.from({ length: MAX_CANDIDATE_ROUTES }, (_, i) => i + 1).map(
              (count) => (
                <option key={count} value={count}>
                  {count}
                </option>
              ),
            )}
          </select>
        </label>
      </div>

      <div className="section-actions">
        <button
          type="button"
          className="primary"
          disabled={controlsDisabled || !targetRas}
          onClick={() => void compute()}
        >
          {localBusy ? "Computing routes…" : "Compute access routes"}
        </button>
      </div>

      {error && (
        <p role="alert" className="method-note">
          {error}
        </p>
      )}

      {currentData?.status === "stale" && (
        <p className="method-note">
          Saved access routes are stale because the accepted vessel mask or case
          changed. Recompute to refresh routes.
        </p>
      )}

      {activeResult && selectedRoute && (
        <div>
          <p className="muted small">
            Tree: {activeResult.tree_summary.edge_count} edges (
            {activeResult.tree_summary.total_length_mm.toFixed(1)} mm) · wall
            fit median {activeResult.wall_error_mm.median_mm.toFixed(2)} mm (p95{" "}
            {activeResult.wall_error_mm.p95_mm.toFixed(2)} mm) · snap{" "}
            {activeResult.target_snap_distance_mm.toFixed(2)} mm
            {activeResult.tree_summary.cache_hit ? " · cached tree" : ""}
          </p>

          <div className="point-row" role="tablist" aria-label="Ranked access routes">
            {activeResult.routes.map((route) => (
              <button
                key={route.rank}
                type="button"
                role="tab"
                aria-selected={route.rank === selectedRoute.rank}
                onClick={() => setSelectedRank(route.rank)}
              >
                Route #{route.rank} · {route.length_mm.toFixed(0)} mm · score{" "}
                {route.score.toFixed(2)}
              </button>
            ))}
          </div>

          <div className="point-readout mono">
            Length: {selectedRoute.length_mm.toFixed(1)} mm (tortuosity{" "}
            {selectedRoute.tortuosity_index.toFixed(2)})
            <br />
            Min / median diameter:{" "}
            {selectedRoute.min_lumen_diameter_mm.toFixed(2)} /{" "}
            {selectedRoute.median_lumen_diameter_mm.toFixed(2)} mm
            <br />
            Tightest bend:{" "}
            {selectedRoute.tightest_bend_radius_mm !== null
              ? `${selectedRoute.tightest_bend_radius_mm.toFixed(1)} mm radius`
              : "Straight"}
            <br />
            Worst bifurcation:{" "}
            {selectedRoute.worst_junction_angle_deg !== null
              ? `${selectedRoute.worst_junction_angle_deg.toFixed(1)} deg (${selectedRoute.junction_count} junctions)`
              : "None"}
            <br />
            Guide park:{" "}
            {selectedRoute.guide_parking.distance_from_entry_mm.toFixed(1)} mm
            from entry · distal micro travel{" "}
            {selectedRoute.guide_parking.distal_micro_travel_mm.toFixed(1)} mm (
            {selectedRoute.guide_parking.guide_radius_mm !== null
              ? `${selectedRoute.guide_parking.guide_radius_mm.toFixed(1)} mm radius`
              : "entry"}
            )
            <br />
            Suggested C-arm view ({selectedRoute.working_view.focus_kind.replaceAll("_", " ")}):{" "}
            {selectedRoute.working_view.angle_label} (foreshortening{" "}
            {selectedRoute.working_view.foreshortening_percent.toFixed(1)}%)
          </div>

          <div className="point-row">
            {onFocus && (
              <>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() =>
                    onFocus([...selectedRoute.narrowest_point_ras] as Vec3)
                  }
                >
                  Focus narrowest pinch
                </button>
                <button
                  type="button"
                  disabled={controlsDisabled}
                  onClick={() =>
                    onFocus([...selectedRoute.guide_parking.park_ras] as Vec3)
                  }
                >
                  Focus guide park
                </button>
                {selectedRoute.worst_junction_ras && (
                  <button
                    type="button"
                    disabled={controlsDisabled}
                    onClick={() =>
                      onFocus([...selectedRoute.worst_junction_ras!] as Vec3)
                    }
                  >
                    Focus worst junction
                  </button>
                )}
                {selectedRoute.tightest_bend_point_ras && (
                  <button
                    type="button"
                    disabled={controlsDisabled}
                    onClick={() =>
                      onFocus([
                        ...selectedRoute.tightest_bend_point_ras!,
                      ] as Vec3)
                    }
                  >
                    Focus tightest bend
                  </button>
                )}
              </>
            )}
            {onSendToCArm && (
              <button
                type="button"
                className="primary"
                disabled={controlsDisabled}
                onClick={() => onSendToCArm(buildCArmHandoff(selectedRoute, key))}
              >
                Send to C-arm Studio
              </button>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
