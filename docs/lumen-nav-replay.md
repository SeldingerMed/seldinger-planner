# Lumen navigation replay (Phase 2)

Phase 2 adds an isolated `.runtime/lumen-solver-runtime` worker that installs the pinned upstream Apache-2.0 `seldinger-lumen` package (`199ed5a7feb9a3ac77fd889f892e0815bbb1e6d5`), `newton` (`6dfe7303d9ca50f7505cac31bee9885c813d89d7`), and `warp-lang` (`1.16.0`) with SHA-256 hash verification (`requirements/lumen-solver.txt`).

Given an accepted millimeter-calibrated binary vessel mask, an operator-marked target point in RAS millimeters, an optional access entry point, a guidewire preset (`auto`, `micro`, or `0.035`), an optional guide catheter radius, and a step budget (`20` to `300`), the worker:

1. Reuses Phase 1's cached `VascularTree` asset (`<blob_dir>/lumen-cache/<mask_sha256>.json.gz`) when valid, avoiding redundant surface voxelization and skeletonization.
2. Splits the target (and optional entry) directly into the full branching `Asset` while preserving all side branches and compensating for rotation-minimizing frame twist on split cross-sections.
3. Runs Lumen's Newton/Warp `TreeNavEnv` on CPU under the scripted probing `FollowPolicy`, recording per-step wire node coordinates, wall force, bend radius, hub/tip rotation, torque lag, and off-route state.
4. Extracts peak wall-force, tightest-bend, and deduplicated stall/pullback hotspots, subsamples frames to at most `120` frames while pinning every hotspot and extremum frame, and converts all coordinates back to patient **RAS** millimeters.

## Modeling scope and non-clinical disclosure

Every navigation replay payload carries `clinical_validation: false`, `device_calibrated: false`, `operator_confirmation_required: true`, and the following explicit `physics_disclosure` statements aligned with `lumen.wire_data`:

- Simulates only the distal 30 mm of the guidewire driven kinematically at its proximal end; proximal shaft compliance and full-length torque attenuation are not modeled.
- Quasi-static settling per step with isotropic Coulomb wall friction (0.03); realistic inertia, whip, pulsatile blood flow, and deformable vessel walls are not modeled.
- Contact barrier engages 0.3 mm before wall contact; vessels narrower than about 1 mm can register wall load before geometric contact.
- Wall forces are device-referenced model units scaled to published Glidewire flexural rigidity, not clinically validated vessel injury or perforation thresholds.

## Install and verify

From the repository root:

```sh
uv venv --python 3.11 .runtime/lumen-solver-runtime
uv pip sync --python .runtime/lumen-solver-runtime/bin/python --require-hashes requirements/lumen-solver.txt
env -u PYTHONPATH SELDINGER_RUN_LUMEN_SOLVER_TESTS=1 .runtime/lumen-solver-runtime/bin/python -m pytest -q tests/lumen_solver
```

The lightweight API server never imports NumPy, NiBabel, Lumen, Warp, or Newton. If `.runtime/lumen-solver-runtime` is absent, the worker fails closed rather than synthesizing placeholder physics.

Note on archive hash stability: `requirements/lumen-solver.in` pins `seldinger-lumen` and `newton` at immutable commit SHAs via GitHub's archive endpoint. If GitHub changes gzip archive serialization, regenerate `requirements/lumen-solver.txt` with `uv pip compile requirements/lumen-solver.in --python-version 3.11 --generate-hashes --output-file requirements/lumen-solver.txt`.

## Endpoints

- `GET /api/cases/{case_id}/lumen/nav-replay`
- `POST /api/cases/{case_id}/lumen/nav-replay`

Requests require a confirmed millimeter source, a current accepted vessel mask, exact `artifact_version` and `reference_revision`, and typed `parameters`: `target_ras` (required, checked against the trusted native grid), optional `entry_ras` (checked against the native grid and distinct from `target_ras`), `wire` (`"auto"`, `"micro"`, or `"0.035"`, default `"auto"`), optional `guide_radius_mm` (`0.5` to `15.0` mm, or `null` for Lumen auto parking), and `max_steps` (`20` to `300`, default `120`).

Responses return `Cache-Control: no-store`. Out-of-grid anchors or schema violations return `422` on compute; non-millimeter units return `409` on both `GET` and `POST`; a missing accepted vessel mask or revision/dependency drift returns `409` on `POST` and surfaces on `GET` as a `200` response with `current.status == "stale"` (or `"not_computed"` when no replay has been stored). Concurrent native work returns `429`; worker failures, tampered outputs, or SQLite errors return sanitized `503` without storing a result. A post-compute `409` can follow persistence when case or source state changes right after the write and requires reloading saved state rather than assuming rollback. Accepting a newer vessel mask automatically marks previously stored replays `stale`.

`GET /api/cases/{case_id}/local-brief` includes a scalar-only `lumen_nav_replay` summary and Markdown section with no frame arrays, wire nodes, or coordinates; if stored replay evidence is unavailable (`503`), the brief degrades `lumen_nav_replay.status` to `"unavailable"` without failing the remaining sections.
