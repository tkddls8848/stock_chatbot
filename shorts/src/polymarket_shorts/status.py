"""텔레그램 관리 패널(`/shorts`)이 묻는 제작·검수 상태.

봇은 이 패키지를 import하지 않는다. `python -m polymarket_shorts.cli --status`를
하위 프로세스로 부르고 stdout의 JSON 한 줄을 읽는다 — 그 JSON이 둘 사이의 계약이다.
폴더 구조(날짜 폴더·`workflow.json`의 현재 수정본)를 아는 것은 쇼츠뿐이라 여기에 둔다.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .config import Settings
from .core.storage import read_json
from .review import REVIEW_FILE, ReviewError
from .workflow import current_target

_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def latest_root(settings: Settings) -> Path | None:
    """가장 최근 제작일 폴더. 선별만 하고 영상이 없는 날(적합 이슈 없음)도 포함한다."""
    if not settings.output_dir.is_dir():
        return None
    days = sorted(p for p in settings.output_dir.iterdir() if p.is_dir() and _DAY.fullmatch(p.name))
    return days[-1] if days else None


def _long_status(settings: Settings) -> dict[str, Any] | None:
    """가장 최근 롱폼의 검수·게시 상태. 영상이 아직 없으면 None."""
    base = settings.output_dir / "long"
    days = sorted(p for p in base.iterdir() if p.is_dir() and _DAY.fullmatch(p.name)) if base.is_dir() else []
    for root in reversed(days):
        if not (root / REVIEW_FILE).is_file():
            continue
        try:
            target = current_target(root)
            record = read_json(target / REVIEW_FILE)
            from .youtube import uploaded_record
            uploaded = uploaded_record(target, record)
        except ReviewError as error:
            return {"date": root.name, "failure": str(error)}
        video = target / str(record.get("video") or "")
        # 텔레그램 미리보기는 저화질 사본을 보낸다.
        if (target / "preview.mp4").is_file():
            video = target / "preview.mp4"
        return {
            "date": root.name, "review_status": record.get("status"),
            "duration_seconds": record.get("duration_seconds"),
            "video_path": str(video) if video.is_file() else None,
            "video_bytes": video.stat().st_size if video.is_file() else None,
            "metadata": record.get("youtube") or {}, "approval": read_json(root / "approval.json"),
            "uploaded": bool(uploaded.get("video_id")), "url": uploaded.get("url"),
        }
    return None


def current_status(settings: Settings, *, root: Path | None = None) -> dict[str, Any]:
    from .accuracy import summary
    saved = read_json(settings.output_dir / "state" / "accuracy.json")
    accuracy = ({k: v for k, v in summary(saved["records"]).items() if k != "buckets"}
                if "records" in saved else None)
    root = root or latest_root(settings)
    long = _long_status(settings)
    if root is None:
        return {"state": "empty", "accuracy": accuracy, "long": long, "output_dir": str(settings.output_dir),
                "uploaded": False, "url": None}
    selection = read_json(root / "selection.json")
    payload: dict[str, Any] = {
        "state": "ok",
        "accuracy": accuracy,
        "long": long,
        "date": root.name,
        "root": str(root),
        "selection_status": selection.get("status"),
        "failure": selection.get("error") or selection.get("failed_stage"),
        "uploaded": False,
        "url": None,
    }
    if not (root / REVIEW_FILE).is_file() and not (root / "workflow.json").is_file():
        payload["review_status"] = None
        return payload
    try:
        target = current_target(root)
    except ReviewError as error:
        return {**payload, "state": "error", "failure": str(error)}
    record = read_json(target / REVIEW_FILE)
    from .youtube import uploaded_record
    try:
        uploaded = uploaded_record(target, record)
    except ReviewError as error:
        return {**payload, "state": "error", "failure": str(error)}
    payload.update(uploaded=bool(uploaded.get("video_id")), url=uploaded.get("url"))
    video = target / str(record.get("video") or "")
    payload.update({
        "target": str(target),
        "revision": target != root,
        "review_status": record.get("status"),
        "produced_at": record.get("produced_at"),
        "duration_seconds": record.get("duration_seconds"),
        "video_path": str(video) if video.is_file() else None,
        "video_bytes": video.stat().st_size if video.is_file() else None,
        "metadata": record.get("youtube") or {},
        "approval": read_json(root / "approval.json"),
    })
    return payload
