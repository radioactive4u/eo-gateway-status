"""Load and atomically save the status documents."""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load_json(path: Path, default: dict) -> dict:
    path = Path(path)
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return default
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return data


def dump_json(payload: dict) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def write_text_atomic(path: Path, text: str) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def load_state(status_path: Path, history_path: Path) -> tuple[dict, dict]:
    status = load_json(
        status_path,
        {
            "schema_version": 1,
            "gateways": [],
            "transitions": [],
            "vantages": {},
        },
    )
    history = load_json(history_path, {"schema_version": 1, "gateways": {}, "freshness": {}})
    return status, history


def persist(status: dict, history: dict, rss: str, status_path: Path, history_path: Path, rss_path: Path) -> None:
    write_text_atomic(status_path, dump_json(status))
    write_text_atomic(history_path, dump_json(history))
    write_text_atomic(rss_path, rss)
