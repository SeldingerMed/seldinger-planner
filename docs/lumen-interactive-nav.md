# Lumen interactive navigation session (Phase 3)

Phase 3 adds live interactive guidewire rehearsal using Lumen's `TreeNavEnv`, `lumen.agent.session.Session`, and contrast road-map fluoroscopy renderer (`lumen.agent.render`) running inside the isolated `.runtime/lumen-solver-runtime` worker.

Unlike Phase 2's one-shot `FollowPolicy` rollout, Phase 3 runs a persistent bounded NDJSON subprocess worker (`planner.lumen_session_worker`) so an operator can interactively push, pull, rotate the shaped wire tip, adjust simulated C-arm angles (LAO/RAO, CRA/CAU, field of view) at zero procedure steps, watch live road-map fluoroscopy PNG frames and mechanical telemetry, and conclude the attempt with simulator-verified target confirmation.

## Coordinate frame and C-arm angle parity

Planner represents source volumes, masks, landmarks, and C-arm geometry (`planner.carm_geometry.view_frame`) in patient **RAS** millimeters (`+x` right, `+y` anterior, `+z` superior). Lumen's solver and `lumen.agent.render` operate in DICOM **LPS** millimeters (`+x` left, `+y` posterior, `+z` superior).

Both conventions use positive primary angles for **LAO**, positive secondary angles for **cranial**, image-right = patient's left at AP (0/0), and image-up = cranial. Under the proper `diag(-1, -1, 1)` RAS/LPS transform, `lumen.agent.render.View` and `planner.carm_geometry.view_frame` project identical 3D points to identical detector axes.

## Modeling scope and non-clinical disclosure

Every interactive session snapshot carries `clinical_validation: false`, `device_calibrated: false`, `operator_confirmation_required: true`, and the same four explicit `physics_disclosure` statements as Phase 2:

- Simulates only the distal 30 mm of the guidewire driven kinematically at its proximal end; proximal shaft compliance and full-length torque attenuation are not modeled.
- Quasi-static settling per step with isotropic Coulomb wall friction (0.03); realistic inertia, whip, pulsatile blood flow, and deformable vessel walls are not modeled.
- Contact barrier engages 0.3 mm before wall contact; vessels narrower than about 1 mm can register wall load before geometric contact.
- Wall forces are device-referenced model units scaled to published Glidewire flexural rigidity, not clinically validated vessel injury or perforation thresholds.

## Worker isolation and bounds

- Reuses `.runtime/lumen-solver-runtime` (`requirements/lumen-solver.txt`) and Phase 1's cached `VascularTree` (`<blob_dir>/lumen-cache/<mask_sha256>.json.gz`).
- Redirects C-level `fd 1` to `/dev/null` and streams length-bounded NDJSON over a duplicated output descriptor so Warp/Newton banners never corrupt responses.
- Enforces strict per-command deadlines (`120` s start, `60` s move/view/finish), bounded request (`16` KiB) and response (`256` KiB) sizes, allowlisted environment with single-thread BLAS/OMP, and process-group `SIGKILL` teardown on close, timeout, or error.

## Local HTTP API and session lifecycle

All endpoints require confirmed millimeter source geometry, a current accepted `vessel` mask, and matching `artifact_version` / `reference_revision`, and emit `Cache-Control: no-store`:

- `POST /api/cases/{case_id}/lumen/nav-sessions`: start one interactive session (`target_ras`, optional `entry_ras`, `wire`, optional `guide_radius_mm`, `max_steps`, `initial_lao_deg`, `initial_cra_deg`).
- `POST /api/cases/{case_id}/lumen/nav-sessions/{session_id}/move`: push/pull (`advance_mm` in `[-20, 20]`) and turn (`rotate_deg` in `[-180, 180]`).
- `POST /api/cases/{case_id}/lumen/nav-sessions/{session_id}/view`: adjust simulated C-arm angles (`lao_deg` in `[-90, 90]`, `cra_deg` in `[-45, 45]`, optional `field_mm` in `[20, 400]`) at zero procedure steps.
- `POST /api/cases/{case_id}/lumen/nav-sessions/{session_id}/finish`: end the attempt with operator claim (`reached: true | false`); the simulator independently judges arrival and flags false claims.
- `DELETE /api/cases/{case_id}/lumen/nav-sessions/{session_id}`: close the active session subprocess and release its slot.

Lifecycle bounds (`planner.lumen_session_manager`):

- At most one active interactive session at a time (`429` when another session, command, or native inference job is running).
- Idle TTL (`300` s) and hard session TTL (`900` s), plus automatic worker termination on terminal state (`done: true`), mid-session case/source/mask drift (`409`), worker failure or contract validation failure (`503`), and server shutdown.

## Verify locally

```sh
env -u PYTHONPATH SELDINGER_RUN_LUMEN_SOLVER_TESTS=1 .runtime/lumen-solver-runtime/bin/python -m pytest -q tests/lumen_solver
```
