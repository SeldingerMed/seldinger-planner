"""Dependency-bound SQLite ledger for Lumen Phase 2 navigation replays."""

import hashlib
import json
import secrets
from contextlib import closing

from planner.geometry_state import GeometryConflict, GeometryLedger
from planner.lumen_contract import encoded
from planner.lumen_replay_contract import LUMEN_REPLAY_ALGORITHM_VERSION
from planner.workspace import _connect

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lumen_replay_results (
 result_id TEXT PRIMARY KEY,
 case_id TEXT NOT NULL REFERENCES cases(case_id),
 dependencies TEXT NOT NULL,
 parameters TEXT NOT NULL,
 result TEXT NOT NULL,
 created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS lumen_replay_case ON lumen_replay_results(case_id);
"""


class LumenReplayLedger:
    def __init__(self, db_path):
        self.db_path = db_path
        self.geometry = GeometryLedger(db_path)
        with closing(_connect(db_path)) as conn, conn:
            conn.executescript(_SCHEMA)

    def _capture(self, conn, case_id, source_revision):
        case = self.geometry._case(conn, case_id)
        if case["spatial_units"] != "mm":
            raise GeometryConflict("Confirmed millimeter source geometry is required")
        row = conn.execute(
            "SELECT * FROM segmentation_candidates WHERE case_id=? AND role='vessel' "
            "AND status='accepted' ORDER BY segmentation_revision DESC LIMIT 1",
            (case_id,),
        ).fetchone()
        if (
            row is None
            or row["image_sha256"] != case["image_sha256"]
            or row["reference_revision"] != source_revision
        ):
            raise GeometryConflict("A current accepted vessel mask is required")
        return {
            "case_id": case_id,
            "image_sha256": case["image_sha256"],
            "artifact_version": str(case["artifact_version"]),
            "source_revision": source_revision,
            "algorithm_version": LUMEN_REPLAY_ALGORITHM_VERSION,
            "masks": {
                "vessel": {
                    key: row[key]
                    for key in ("candidate_id", "mask_sha256", "segmentation_revision")
                }
            },
        }

    def snapshot(self, case_id, source_revision):
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN")
            return self._capture(conn, case_id, source_revision)

    def store(self, case_id, source_revision, snapshot, parameters, result):
        result_id = secrets.token_urlsafe(16)
        raw_parameters = encoded(parameters)
        raw_result = encoded(result)
        with closing(_connect(self.db_path)) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            if self._capture(conn, case_id, source_revision) != snapshot:
                raise GeometryConflict(
                    "Lumen navigation replay dependencies changed during computation"
                )
            conn.execute(
                "INSERT INTO lumen_replay_results(result_id,case_id,dependencies,parameters,result) "
                "VALUES(?,?,?,?,?)",
                (result_id, case_id, encoded(snapshot), raw_parameters, raw_result),
            )
        return {
            "status": "current",
            "result_id": result_id,
            "dependencies": snapshot,
            "parameters": json.loads(raw_parameters),
            "parameters_sha256": hashlib.sha256(raw_parameters.encode()).hexdigest(),
            "result": json.loads(raw_result),
        }

    def current(self, case_id, source_revision):
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN")
            # Deliberate existence check: raises GeometryConflict if the case was deleted.
            self.geometry._case(conn, case_id)
            row = conn.execute(
                "SELECT * FROM lumen_replay_results WHERE case_id=? ORDER BY rowid DESC LIMIT 1",
                (case_id,),
            ).fetchone()
            if row is None:
                return {"status": "not_computed", "result": None}
            try:
                snapshot = self._capture(conn, case_id, source_revision)
            except GeometryConflict:
                snapshot = None
            if snapshot != json.loads(row["dependencies"]):
                return {"status": "stale", "result_id": row["result_id"], "result": None}
            parameters = json.loads(row["parameters"])
            return {
                "status": "current",
                "result_id": row["result_id"],
                "dependencies": snapshot,
                "parameters": parameters,
                "parameters_sha256": hashlib.sha256(encoded(parameters).encode()).hexdigest(),
                "result": json.loads(row["result"]),
            }
