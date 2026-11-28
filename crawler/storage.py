"""
FANZA data persistence helpers.

Runtime data may live in a Docker volume while repository seed data is copied
into the image at /var/www/ranking-site/data-seed. All crawler reads/writes go
through this module so seed and runtime payloads are compared consistently.
"""
from __future__ import annotations

import datetime
import json
import os
import shutil
import re
import tempfile
from contextlib import contextmanager
from zoneinfo import ZoneInfo
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("FANZA_DATA_DIR", ROOT / "data"))
SEED_DATA_DIR = Path(os.environ.get("FANZA_SEED_DATA_DIR", ROOT / "data-seed"))
RAW_DIR = DATA_DIR / "raw"
SEED_RAW_DIR = SEED_DATA_DIR / "raw"
RANKING_FILE = DATA_DIR / "ranking.json"
SHANGHAI = ZoneInfo("Asia/Shanghai")


def today_shanghai() -> datetime.date:
    return datetime.datetime.now(SHANGHAI).date()


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as fp:
            temporary = Path(fp.name)
            os.chmod(temporary, 0o644)
            json.dump(payload, fp, ensure_ascii=False, indent=2)
            fp.flush()
            os.fsync(fp.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


@contextmanager
def update_lock():
    """Serialize scheduled updates and API-triggered crawler subprocesses."""
    import fcntl
    ensure_data_dirs()
    with (DATA_DIR / ".update.lock").open("a") as fp:
        fcntl.flock(fp, fcntl.LOCK_EX)
        yield


def ensure_data_dirs() -> None:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "covers").mkdir(parents=True, exist_ok=True)


def now_iso() -> str:
    return datetime.datetime.now(SHANGHAI).isoformat(timespec="seconds")


def normalize_month(month: str | None) -> str:
    if not isinstance(month, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{1,2}", month):
        return ""
    try:
        year, month_no = map(int, month.split("-"))
        datetime.date(year, month_no, 1)
        return f"{year:04d}-{month_no:02d}"
    except ValueError:
        return ""


def is_2026_or_later(month: str | None) -> bool:
    normalized = normalize_month(month)
    return bool(normalized and normalized >= "2026-01")


def is_complete_month(month: str | None, today: datetime.date | None = None) -> bool:
    normalized = normalize_month(month)
    if not normalized:
        return False
    today = today or today_shanghai()
    year, month_no = map(int, normalized.split("-"))
    return (year, month_no) < (today.year, today.month)


def load_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
            return None
        if not normalize_month(payload.get("month")) or not all(isinstance(x, dict) for x in payload["items"]):
            return None
        return payload
    except (FileNotFoundError, json.JSONDecodeError, UnicodeError):
        return None


def _item_count(payload: dict[str, Any] | None) -> int:
    if not payload:
        return -1
    items = payload.get("items")
    return len(items) if isinstance(items, list) else 0


def mark_month_payload(payload: dict[str, Any], origin: str | None = None) -> dict[str, Any]:
    month = normalize_month(payload.get("month"))
    if month:
        payload["month"] = month
        # A snapshot taken during the month never becomes final merely by aging.
        fetched = None
        try:
            fetched_at = datetime.datetime.fromisoformat(payload.get("fetched_at", ""))
            if fetched_at.tzinfo:
                fetched_at = fetched_at.astimezone(SHANGHAI)
            fetched = fetched_at.date()
        except (TypeError, ValueError):
            pass
        items = payload.get("items") or []
        full_ranking = (len(items) == 100
                        and all(isinstance(item, dict) and type(item.get("rank")) is int for item in items)
                        and {item["rank"] for item in items} == set(range(1, 101)))
        payload["complete_month"] = bool(
            not payload.get("unavailable") and full_ranking
            and fetched and is_complete_month(month, today=fetched)
        )
        if not payload["complete_month"]:
            payload.pop("completed_at", None)
    if origin:
        payload["origin"] = origin
    if payload.get("complete_month") and not payload.get("completed_at"):
        payload["completed_at"] = payload["fetched_at"]
    return payload


def payload_score(payload: dict[str, Any] | None) -> tuple[int, int, int, float]:
    if not payload:
        return (-1, -1, -1, -1)
    unavailable = 1 if payload.get("items") and not payload.get("unavailable") else 0
    complete = 1 if payload.get("complete_month") else 0
    count = _item_count(payload)
    try:
        fetched_at = datetime.datetime.fromisoformat(payload.get("fetched_at", ""))
        fetched = fetched_at.replace(tzinfo=fetched_at.tzinfo or SHANGHAI).timestamp()
    except (TypeError, ValueError):
        fetched = 0
    return (unavailable, complete, count, fetched)


def better_payload(
    current: dict[str, Any] | None,
    candidate: dict[str, Any] | None,
    *,
    prefer_candidate: bool = False,
) -> dict[str, Any] | None:
    if not candidate:
        return current
    if not current:
        return candidate

    current = mark_month_payload(current)
    candidate = mark_month_payload(candidate)
    if prefer_candidate and candidate.get("items") and not candidate.get("unavailable"):
        if not current.get("complete_month") or candidate.get("complete_month"):
            return candidate
    return candidate if payload_score(candidate) > payload_score(current) else current


def month_paths(month: str) -> tuple[Path, Path]:
    normalized = normalize_month(month)
    if not normalized:
        raise ValueError(f"无效月份: {month!r}")
    return RAW_DIR / f"{normalized}.json", SEED_RAW_DIR / f"{normalized}.json"


def read_month_payload(month: str, *, repair: bool = True) -> dict[str, Any] | None:
    runtime_path, seed_path = month_paths(month)
    runtime = load_json(runtime_path)
    original = json.dumps(runtime, sort_keys=True)
    if runtime and normalize_month(runtime.get("month")) != normalize_month(month):
        runtime = None
    seed = load_json(seed_path) if is_2026_or_later(month) else None
    if seed and normalize_month(seed.get("month")) != normalize_month(month):
        seed = None
    if seed:
        seed = mark_month_payload(seed, origin="repository-seed")

    best = better_payload(runtime, seed)
    if best:
        best = mark_month_payload(best)

    if repair and best and best is not runtime:
        write_month_payload(best, reason="seed-repair", prefer_new=True)
    elif repair and runtime and best is runtime:
        marked = mark_month_payload(runtime)
        if json.dumps(marked, sort_keys=True) != original:
            atomic_write_json(runtime_path, marked)
    return best


def write_month_payload(
    payload: dict[str, Any],
    *,
    reason: str = "write",
    prefer_new: bool = False,
) -> dict[str, Any]:
    ensure_data_dirs()
    payload = mark_month_payload(payload)
    month = payload.get("month")
    if not month:
        raise ValueError("payload 缺少 month 字段")

    runtime_path, seed_path = month_paths(month)
    current = load_json(runtime_path)
    if current and normalize_month(current.get("month")) != month:
        current = None
    seed = load_json(seed_path) if is_2026_or_later(month) else None
    if seed and normalize_month(seed.get("month")) != month:
        seed = None

    best = better_payload(current, seed)
    best = better_payload(best, payload, prefer_candidate=prefer_new)
    best = mark_month_payload(best or payload)
    best["saved_at"] = now_iso()
    best["save_reason"] = reason
    if reason == "seed-repair":
        best["origin"] = "repository-seed"

    atomic_write_json(runtime_path, best)
    return best


def sync_seed_data() -> dict[str, Any]:
    ensure_data_dirs()
    copied = []
    repaired = []

    if SEED_DATA_DIR.exists():
        for child in SEED_DATA_DIR.iterdir():
            if child.name == "raw":
                continue
            target = DATA_DIR / child.name
            if child.is_dir():
                if not target.exists():
                    shutil.copytree(child, target)
                    copied.append(child.name)
            elif not target.exists():
                shutil.copy2(child, target)
                copied.append(child.name)

    if SEED_RAW_DIR.exists():
        for seed_file in sorted(SEED_RAW_DIR.glob("*.json")):
            month = seed_file.stem
            if not is_2026_or_later(month):
                continue
            before = payload_score(load_json(RAW_DIR / seed_file.name))
            after = read_month_payload(month, repair=True)
            if after and payload_score(after) != before:
                repaired.append(month)

    return {"copied": copied, "repaired_months": repaired}
