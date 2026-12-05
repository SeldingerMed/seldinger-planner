# Lumen vascular-tree access routes (Phase 1)

Phase 1 adds an isolated `.runtime/lumen-runtime` worker that installs the upstream Apache-2.0 `seldinger-lumen` package at a pinned commit and hash (`requirements/lumen.txt`), converts an accepted millimeter-calibrated binary vessel mask into a branching `VascularTree`, caches that tree by mask SHA-256, and ranks candidate geometric access routes to an operator-marked lesion target.

These outputs are geometric pre-procedural planning diagnostics, not clinically validated vessel diameters, calibrated catheter compatibility determinations, or treatment recommendations.

## Install and verify

From the repository root:

```sh
uv venv --python 3.11 .runtime/lumen-runtime
uv pip sync --python .runtime/lumen-runtime/bin/python --require-hashes requirements/lumen.txt
env -u PYTHONPATH SELDINGER_RUN_LUMEN_TESTS=1 .runtime/lumen-runtime/bin/python -m pytest -q tests/lumen_runtime
```

This runtime does not install Newton, Warp, PyTorch, or trained model weights. Missing runtimes fail closed rather than substituting synthetic values.

Note on archive hash stability: `requirements/lumen.in` pins `seldinger-lumen` at an immutable commit SHA (`199ed5a7feb9a3ac77fd889f892e0815bbb1e6d5`) via GitHub's archive endpoint. Because GitHub generates commit archives on demand, if GitHub changes gzip archive serialization, regenerate `requirements/lumen.txt` with `uv pip compile requirements/lumen.in --python-version 3.11 --generate-hashes -o requirements/lumen.txt` (or pin a published release wheel/sdist once `seldinger-lumen` ships release artifacts).

## Coordinate frame boundary

Seldinger Planner stores source volumes, masks, landmarks, and C-arm projection geometry in patient **RAS** millimeters (`+x` right, `+y` anterior, `+z` superior). Lumen's `scan_import` pipeline operates in DICOM **LPS** millimeters (`+x` left, `+y` posterior, `+z` superior).

`planner/lumen_contract.py` applies an explicit `diag(-1, -1, 1, 1)` transform (determinant `+1`, preserving surface handedness) at the worker boundary for source affines and anchors, and converts every extracted branch centerline, route polyline, guide-parking station, and C-arm working-view isocenter back to patient **RAS** millimeters.

## Route ranking and diagnostics

For each candidate route reaching the snapped lesion target (either from an operator-supplied access anchor or from auto-detected caudal leaf ends), `planner/lumen_routes.py` computes:

- Total arc length, chord length, and tortuosity index (`length_mm / chord_mm`).
- Minimum and median branch-blended lumen diameter (`2 * R(s, theta)` sampled around 16 circumferential rays), plus the RAS coordinate of the narrowest lumen pinch.
- Tightest local bend radius on a 2 mm resampled polyline and its RAS coordinate.
- Bifurcation count (tree nodes of degree >= 3) and worst deflection angle in degrees.
- Guide catheter parking station (matching Lumen's `guide_start` / `auto_guide_start` semantics) and remaining distal microcatheter travel.
- A low-foreshortening C-arm working-view proposal centered on the worst bifurcation (or tightest bend / target segment), using Planner's `dicom_xa_patient_longitude_latitude_ras_v1` convention.
- A transparent additive score (`score_components`: length, caliber, tortuosity, bend, junction) whose components sum to `score`.

## Cache invalidation

The extracted `VascularTree` asset and Lumen wall-error report are cached atomically under `<blob_dir>/lumen-cache/<mask_sha256>.json.gz`, bound to `algorithm_version`, `lumen_commit`, `mask_sha256`, `grid_shape`, and `affine_ras`. Accepting a new or SAM-corrected vessel mask changes `mask_sha256` and bypasses stale cached trees automatically.

## Endpoints

- `GET /api/cases/{case_id}/lumen/access-routes`
- `POST /api/cases/{case_id}/lumen/access-routes`

Requests require a confirmed millimeter source, a current accepted vessel mask, exact `artifact_version` and `reference_revision`, and typed `parameters`: `target_ras` (required, checked against the trusted native grid), optional `entry_ras` (checked against the native grid and distinct from `target_ras`), optional `guide_radius_mm` (`0.5` to `15.0` mm, or `null` for Lumen auto parking), and `max_routes` (`1` to `5`, default `3`).

Responses return `Cache-Control: no-store`. Out-of-grid anchors or schema violations return `422`; missing accepted vessel mask, non-millimeter units, or revision/dependency drift return `409`; concurrent native work returns `429`; worker failures, tampered outputs, or SQLite errors return sanitized `503` without storing a result. A post-compute `409` can follow persistence when case or source state changes right after the write and requires reloading saved state rather than assuming rollback. Accepting a newer vessel mask automatically marks previously stored access routes `stale`.

`GET /api/cases/{case_id}/local-brief` includes a scalar-only `lumen_access_routes` summary and Markdown section with no polyline or coordinate arrays; if stored Lumen evidence is unavailable (`503`), the brief degrades `lumen_access_routes.status` to `"unavailable"` without failing the remaining sections.

