"""주간 롱폼의 재료: 한 주의 관심 추이와 다음 주 공식 일정(운영자 지시 2026-11-30, 2026-12-01).

롱폼은 그날의 질문을 알리지 않고 일주일 호흡으로 본다. 관심 추이는 매일 남기는 추적 기록(`watch/ledger/`)의 누적
참여 규모를 이레 간격으로 빼서 낸다 — 그 주에 새로 모인 참여다. 숫자는 전부 코드가 계산하고 모델은 쓰지 않는다.
주제 이름은 추적 선정 때 매긴 한국어 흐름 이름(`topics.json`의 `importance`)이고, 시장 전제를 바꾸지 않는 판
(중요도 2 미만)은 세지 않는다.
"""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

from .config import Settings
from .core.storage import read_json
from .markets import number
from .watch import MIN_IMPORTANCE, ledger_dir, watch_dir

def _ledger(settings: Settings, day: date) -> dict[str, dict]:
    """그날의 기록. 그날 제작이 없었으면 하루 앞뒤를 쓴다."""
    for shift in (0, -1, 1):
        rows = read_json(ledger_dir(settings) / f"{(day + timedelta(days=shift)).isoformat()}.json").get("events")
        if rows:
            return {row["id"]: row for row in rows}
    return {}


def _gains(later: dict, earlier: dict, themes: dict) -> dict[str, dict[str, float]]:
    """흐름 이름 → {이벤트 ID: 두 기록 사이에 늘어난 참여 규모}."""
    gains: dict[str, dict[str, float]] = {}
    for identity, row in later.items():
        mark = themes.get(row.get("topic_key")) or {}
        if identity not in earlier or (mark.get("importance") or 0) < MIN_IMPORTANCE or not mark.get("theme"):
            continue
        added = max(0.0, (number(row.get("volume")) or 0) - (number(earlier[identity].get("volume")) or 0))
        gains.setdefault(mark["theme"], {})[identity] = added
    return gains


def interest_trend(settings: Settings, today: date, *, count: int) -> list[dict[str, Any]]:
    """이번 주에 참여가 가장 많이 늘어난 흐름. 기록이 일주일치가 안 되면 빈 목록이다.

    `previous`는 그 전 이레의 증가분이고, 두 주 전 기록이 없으면 None이다. 지난주와는 이번 주와 같은 이벤트만
    견준다 — 새로 생긴 판 때문에 늘어난 것처럼 보이지 않게.
    """
    themes = read_json(watch_dir(settings) / "topics.json").get("importance") or {}
    now, week, fortnight = (_ledger(settings, today - timedelta(days=back)) for back in (0, 7, 14))
    current = _gains(now, week, themes)
    previous = _gains(week, fortnight, themes) if fortnight else {}
    total = sum(sum(rows.values()) for rows in current.values())
    result = []
    for theme, rows in current.items():
        added = sum(rows.values())
        if added <= 0:
            continue
        before = previous.get(theme) or {}
        common = set(rows) & set(before)
        result.append({
            "theme": theme, "added": added, "share": added / total,
            "previous": sum(before.values()) if before else None,
            "change": (sum(rows[i] for i in common) / sum(before[i] for i in common) - 1)
            if common and sum(before[i] for i in common) > 0 else None,
        })
    return sorted(result, key=lambda row: -row["added"])[:count]


CALENDAR = Path(__file__).resolve().parents[2] / "assets" / "calendar.json"


def official_schedule(today: date, *, count: int, path: Path = CALENDAR) -> tuple[list[dict[str, Any]], list[str]]:
    """내일부터 이레 안의 주요 일정과, 일정 자료가 그 주를 다 덮지 못하는 기관 이름.

    `assets/calendar.json`은 각 기관의 공식 일정 페이지에서 읽은 날짜(현지 기준)다. 많으면 중요도(`rank`) 순으로 남긴 뒤
    날짜순으로 읽는다. 자료가 끝난 기관의 일정은 조용히 빠지므로 이름을 돌려줘 검수 원고에 남긴다 — 파일을 갱신해야
    한다.
    """
    data = json.loads(path.read_text(encoding="utf-8"))
    end = today + timedelta(days=7)
    rows = [{**row, "source_name": data["sources"][row["source"]]["name"]} for row in data["events"]
            if today < date.fromisoformat(row["date"]) <= end]
    rows = sorted(rows, key=lambda row: (row["rank"], row["date"]))[:count]
    stale = [source["name"] for source in data["sources"].values() if date.fromisoformat(source["covered_until"]) < end]
    return sorted(rows, key=lambda row: (row["date"], row["rank"])), stale
