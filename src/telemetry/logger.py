"""Append-only JSONL + SQLite mirror of every LLM call (written immediately, never batched)."""
from __future__ import annotations
import json
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, asdict, field, fields
from datetime import datetime, timezone
from typing import Dict, Iterable, List, Optional


@dataclass
class TelemetryRecord:
    call_id: str = ""
    timestamp_utc: str = ""
    run_id: str = ""
    experiment_name: str = ""
    method_name: str = ""
    repo_name: str = ""
    unit_id: str = ""
    tier: str = ""                       # tier1 | tier2 | repair | agent
    model_id: str = ""
    provider: str = ""
    turn_index: int = 0
    billed_uncached_input_tokens: int = 0
    billed_cache_read_tokens: int = 0
    billed_cache_write_tokens: int = 0
    billed_output_tokens: int = 0
    total_billed_tokens: int = 0
    usd_cost: float = 0.0
    effective_cost_equivalent_tokens: float = 0.0
    latency_ms: float = 0.0
    budget_truncated: bool = False
    finish_reason: str = ""
    offline_est_input_tokens: int = 0    # tokenizer estimate made BEFORE the call (measurement-gap diagnostic)
    offline_est_output_tokens: int = 0   # tokenizer estimate of the returned text
    simulated: bool = False              # True for the offline mock provider: numbers are NOT real billing
    error: str = ""


_COLS = [f.name for f in fields(TelemetryRecord)]
_SQL_TYPES = {"int": "INTEGER", "float": "REAL", "bool": "INTEGER", "str": "TEXT"}


def _sql_type(f) -> str:
    t = f.type if isinstance(f.type, str) else f.type.__name__
    return _SQL_TYPES.get(t, "TEXT")


class TelemetryLogger:
    def __init__(self, run_id: str, runs_dir: str = "runs", experiment_name: str = "", method_name: str = ""):
        self.run_id, self.experiment_name, self.method_name = run_id, experiment_name, method_name
        self.run_dir = os.path.join(runs_dir, run_id)
        os.makedirs(self.run_dir, exist_ok=True)
        self.jsonl_path = os.path.join(self.run_dir, "telemetry.jsonl")
        self.db_path = os.path.join(self.run_dir, "telemetry.db")
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        cols = ", ".join(f"{f.name} {_sql_type(f)}" for f in fields(TelemetryRecord))
        self._db.execute(f"CREATE TABLE IF NOT EXISTS calls ({cols})")
        self._db.commit()

    def log(self, rec: TelemetryRecord) -> TelemetryRecord:
        rec.call_id = rec.call_id or uuid.uuid4().hex
        rec.timestamp_utc = rec.timestamp_utc or datetime.now(timezone.utc).isoformat()
        rec.run_id = rec.run_id or self.run_id
        rec.experiment_name = rec.experiment_name or self.experiment_name
        rec.method_name = rec.method_name or self.method_name
        rec.total_billed_tokens = (rec.billed_uncached_input_tokens + rec.billed_cache_read_tokens
                                   + rec.billed_cache_write_tokens + rec.billed_output_tokens)
        row = asdict(rec)
        with self._lock:
            with open(self.jsonl_path, "a") as fh:
                fh.write(json.dumps(row) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._db.execute(f"INSERT INTO calls ({', '.join(_COLS)}) VALUES ({', '.join('?' * len(_COLS))})",
                             [int(row[c]) if isinstance(row[c], bool) else row[c] for c in _COLS])
            self._db.commit()
        return rec

    def close(self) -> None:
        with self._lock:
            self._db.close()


def read_records(path: str) -> List[Dict]:
    out = []
    if not os.path.exists(path):
        return out
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out
