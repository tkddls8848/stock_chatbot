from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from typing import Any, Sequence

from .client import Snapshot
from .speech import (
    CLOSING_LINE, CLOSING_SCREEN, end_sentence, long_opening_line, opening_line, plain_number,
    speak_leader_change, speak_markets, spoken_day, to_polite_text, to_spoken_question, transition, week_of_month,
    with_particle,
)

_FOLLOWING = ("이번에는", "다음으로", "다음은", "이어서", "마지막으로")
TEASER_END = "자세한 흐름은 토요일 전체판에서 다룹니다."


def _placed(opener: str | None, index: int, count: int) -> str | None:
    """원고를 쓴 뒤 이슈가 빠지면 여는 말의 자리가 바뀐다. 자리와 어긋난 여는 말을 고친다.

    첫 장면이 "이번에는 …로 넘어가 보겠습니다"로 열리거나(2026-10-08 시험: 둘 중 하나가 검증에서 빠졌다), 마지막이
    아닌 장면이 "마지막으로"로 열리면 틀린 말이다. 첫 장면의 이음말은 여는 말째 버리고(대체 문장이 없는 자리라 해설로
    바로 간다), 중간 장면의 "마지막으로"는 그 말만 뗀다. 첫 질문이 아닌 장면의 "먼저"도 그 말만 뗀다 — 빈자리를 채운
    이슈는 혼자 원고를 받아 "먼저 …부터 보겠습니다"로 열린다(2026-11-10 시험: 셋째 장면이 그랬다).
    """
    if not opener:
        return opener
    first = opener.split()[0].rstrip(",")
    if index == 0 and first in _FOLLOWING:
        return None
    if first == "마지막으로" and index < count - 1 or first == "먼저" and index > 0:
        return opener.split(maxsplit=1)[1] if len(opener.split()) > 1 else None
    return opener


def _joined(text: str) -> str:
    """원고 한 조각을 대사에 넣는다. 쉼표로 끝난 조각("먼저 국제유가부터 보면,")은 마침표 없이 다음 조각에 잇는다."""
    if not text:
        return ""
    return text if text.rstrip().endswith(",") else end_sentence(to_polite_text(text))


@dataclass(frozen=True)
class Scene:
    kind: str
    title: str
    kicker: str
    body: str
    narration: str
    accent: str = "gold"
    bullets: tuple[str, ...] = ()
    visual_query: str = "business strategy presentation"
    # 화면이 그리는 선택지. (이름, 정확한 예 확률 문자열, 그 확률 0~1)이고
    # `body`는 같은 내용을 검수 기록용으로 옮겨 적은 글이다. 화면은 예·아니오
    # 쌍 대신 '예' 확률 하나만 큰 숫자와 막대로 보여 준다 — 이지선다에서
    # 아니오는 나머지라 두 번 적을 값이 아니고, 두 줄이 되면 어느 쪽 숫자를
    # 봐야 하는지 한눈에 들어오지 않는다.
    options: tuple[tuple[str, str, float], ...] = ()
    # 이지선다에서 화면에 세운 답. 아니오가 더 많으면 "no"이고 options의 확률은 아니오 쪽이다.
    side: str = "yes"
    metric: str = ""
    metric_label: str = ""
    takeaway: str = ""
    volume_share: float = 0.0
    source_note: str = ""
    evidence: tuple[str, ...] = ()
    selection_note: str = ""
    probability: float | None = None
    source_url: str = ""
    event_id: str = ""
    market_ids: tuple[str, ...] = ()
    # 내레이션에서 확률을 말하기 시작하는 위치(0~1). 0이면 예전 고정 시점을 쓴다.
    options_at: float = 0.0
    # 추적 장면(`kind="watch"`)의 추이선. (날짜, 그날의 예 확률 0~1)을 이른 날부터 담는다.
    trend: tuple[tuple[str, float], ...] = ()
    # 이 장면의 그림 파일(`media.attach_pictures`). `picture`는 화면 위쪽 그림 창에, `cut`은 추적 장면을 여는
    # 전체 화면 컷에 쓴다. 비었거나 파일을 읽지 못하면 그림 없는 화면이다.
    picture: str = ""
    cut: str = ""

    def __post_init__(self) -> None:
        # 제작 원고(`scenario.json`)에서 되읽으면 리스트로 온다. 렌더가 카운트업
        # 프레임마다 조각을 이어 붙이므로 여기서 튜플로 굳힌다.
        object.__setattr__(self, "options", tuple(tuple(row) for row in self.options))
        object.__setattr__(self, "trend", tuple(tuple(row) for row in self.trend))


@dataclass(frozen=True)
class Scenario:
    date: str
    generation_id: str
    source_written_at: str
    scenes: tuple[Scene, ...]
    # 제목·설명이 쓰는 "가장 큰 사실". 여기서 한 번 정해 두면
    # metadata_for가 데이터를 다시 해석하지 않는다.
    lead_label: str = ""
    lead_volume: str = ""
    # "short"(세로, 매일) 또는 "long"(가로, 주 1회). 렌더러와 업로드 조건이 갈린다.
    layout: str = "short"
    # 숏폼 아래 시세 띠(코스피·코스닥·원/달러): (이름, 값, 변화, 방향 -1·0·1). 제작 때 못 읽으면 비어 띠를 그리지 않는다.
    ticker: tuple[tuple[str, str, str, int], ...] = ()

    @property
    def narration(self) -> str:
        return "\n".join(scene.narration for scene in self.scenes)

    def to_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "generation_id": self.generation_id,
            "source_written_at": self.source_written_at,
            "scenes": [{key: value for key, value in asdict(scene).items()
                        if key != "background" or value} for scene in self.scenes],
            "narration": self.narration,
            "lead_label": self.lead_label,
            "lead_volume": self.lead_volume,
            "layout": self.layout,
            "ticker": [list(row) for row in self.ticker],
        }


def _money(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "집계 중"
    if number >= 1_000_000_000:
        return f"{number / 1_000_000_000:.1f}B달러"
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f}M달러"
    if number >= 1_000:
        return f"{number / 1_000:.1f}K달러"
    return f"{number:,.0f}달러"


_VISUAL_QUERIES = {
    "composite": "global cargo shipping containers trade",
    "macro": "central bank finance building",
    "equities": "stock exchange trading floor",
    "geopolitics": "United Nations Security Council meeting",
    "general": "business financial district skyline",
}
# 원고가 배경 묘사(image_scene)를 주지 못했을 때 그릴 장면. 건물 정면(현판에 가짜
# 글자가 그려진다)과 사람(실존 인물 얼굴)을 피한 사물·풍경이다(실측 2026-09-26).
_SCENE_DEFAULTS = {
    "composite": "container ships and port cranes along a harbor at dusk",
    "macro": "a brass balance scale beside stacked gold coins on dark marble, soft window light",
    "equities": "abstract glowing light trails over a night city seen from high above",
    "geopolitics": "a vintage globe on a dark desk beside a ship compass and nautical map shapes",
    "general": "a quiet financial district skyline at dusk seen from across a river",
}


def _points(value: float) -> float:
    """화면·음성이 함께 쓰는 퍼센트 수치(소수 한 자리). 차이는 이 값끼리 뺀다 — 말한 두 숫자와 그 차가 어긋나지 않게."""
    return round(value * 100, 1)


def _signed(delta: float) -> str:
    return f"{'+' if delta > 0 else '−' if delta < 0 else '±'}{plain_number(abs(delta))}%p"


def _named(title: str) -> str:
    """제목만으로 선 한 문장. 질문형 제목에 "입니다"를 붙이면 "…선언할까입니다"가 된다."""
    return f"{title}?" if title.endswith("까") else end_sentence(title)


def _watch_scene(view: dict, shown_stamp: str, *, kicker: str, narration: str, options_at: float,
                 extra: Sequence[str] = ()) -> Scene:
    """추적 주제 하나의 장면. 화면은 지난 30일 추이선·오늘 확률이고 음성은 부르는 쪽이 정한다(`corner.py`)."""
    now, base = _points(view["now"]), _points(view["base"])
    yesterday = None if view["yesterday"] is None else _points(view["yesterday"])
    shown = f"{plain_number(now)}%"
    label, headline = view["label"], view["headline"]
    deadline = datetime.fromisoformat(view["end_date"].replace("Z", "+00:00"))
    first_day, last_day = view["points"][0][0], view["points"][-1][0]
    compared = [f"{view['base_days']}일 전 {plain_number(base)}% → 오늘 {shown} ({_signed(round(now - base, 1))})"]
    if yesterday is not None:
        compared.append(f"어제 {plain_number(yesterday)}% ({_signed(round(now - yesterday, 1))})")
    return Scene(
        kind="watch", title=headline, kicker=kicker,
        body="\n".join([f"{label} — 예 {shown}", *compared]),
        options=((label, shown, view["now"]),), narration=narration, options_at=options_at,
        trend=tuple((day, value) for day, value in view["points"]),
        bullets=(f"{view['base_days']}일 전 · {plain_number(base)}%",
                 f"어제 · {plain_number(yesterday)}%" if yesterday is not None
                 else f"기록 · {len(view['points'])}일",
                 f"종료 예정 · {deadline:%Y-%m-%d} 세계 표준시"),
        metric=shown, metric_label=label, probability=view["now"],
        source_note=f"자료 기준 {shown_stamp}",
        evidence=(f"이벤트 질문: {view['title']}", f"질문(읽지 않음): {view['question']}",
                  f"시장 {view['market_id']}: {view['market_question']} / 예 {shown}",
                  f"확률 기록: {first_day} ~ {last_day} · {len(view['points'])}일치(지난 기록은 원 출처의 일별 값, "
                  "그 뒤는 제작 때 읽은 값)",
                  *compared, *extra,
                  f"이벤트 종료 예정: {deadline:%Y-%m-%d %H:%M %z} (개별 판정 시각과 다를 수 있음)"),
        selection_note=f"추적 주제({view['theme']}) · {view['since']}부터 · 선정 점수 {view['score']}",
        # 새 이슈 장면과 같은 꼴로 그림 묘사를 싣는다(`media.attach_pictures`).
        visual_query=(f"{_VISUAL_QUERIES['general']}; topic: "
                      f"{view.get('image_scene') or _SCENE_DEFAULTS['general']}"),
        event_id=view["event_id"], market_ids=(view["market_id"],),
    )


# 숏폼은 추적 주제가 하루에 이만큼 움직였거나 1위가 바뀐 날에만 한 줄로 예고한다(운영자 승인 2026-11-30).
TEASER_MOVE = .05


def teaser_view(tracked: Sequence[dict]) -> dict | None:
    """숏폼에 예고할 추적 주제 하나. 크게 움직인 것이 없으면 None이다."""
    def move(view: dict) -> float:
        return 0.0 if view.get("yesterday") is None else abs(view["now"] - view["yesterday"])
    moved = [view for view in tracked if move(view) >= TEASER_MOVE - 1e-9 or view.get("previous_leader")]
    return max(moved, key=move) if moved else None


def _teaser_scene(view: dict, shown_stamp: str) -> Scene:
    """숏폼의 추적 주제 한 줄. 언제보다 얼마 움직였다는 말은 읽지 않는다(운영자 지시 2026-11-13)."""
    shown = f"{plain_number(_points(view['now']))}%"
    lead = f"계속 지켜보는 질문도 하나 짚어 보겠습니다. {_named(view['headline'])}"
    numbers = " ".join(part for part in (
        speak_markets("binary", view["headline"], [(view["label"], shown, "", view.get("outlook"))]),
        speak_leader_change(view["previous_leader"], view["label"]) if view.get("previous_leader") else "",
        TEASER_END,
    ) if part)
    narration = f"{lead} {numbers}"
    return _watch_scene(view, shown_stamp, kicker=f"계속 지켜보는 질문 · {view['day']}일째",
                        narration=narration, options_at=len(lead) / len(narration))


def _deep_scene(view: dict, position: int, shown_stamp: str) -> Scene:
    """롱폼의 추적 주제. 일주일 호흡으로 정리한다(운영자 지시 2026-11-30). 숫자·날짜 문장은 코드가 쓴다."""
    now = _points(view["now"])
    last = date.fromisoformat(view["points"][-1][0])
    week = [(day, value) for day, value in view["points"] if (last - date.fromisoformat(day)).days <= 7]
    first_day, first = week[0]
    low, high = min(value for _, value in week), max(value for _, value in week)
    lead = " ".join((
        f"{'먼저' if position == 0 else '다음으로'} 계속 지켜보는 질문입니다. {_named(view['headline'])}",
        end_sentence(to_polite_text(view["context"])),
    ))
    sentences = [speak_markets("binary", view["headline"], [(view["label"], f"{plain_number(now)}%", "",
                                                             view.get("outlook"))])]
    moved = round(now - _points(first), 1)
    ago = (last - date.fromisoformat(first_day)).days
    since = "일주일 전" if ago == 7 else f"{ago}일 전"
    sentences.append(
        f"{since}에도 {plain_number(now)}%로, 한 주 동안 같은 자리에 있었습니다." if moved == 0 else
        f"{since} {plain_number(_points(first))}%에서 {plain_number(abs(moved))}%포인트 "
        f"{'올랐습니다' if moved > 0 else '내렸습니다'}.")
    if round(_points(high) - _points(low), 1) >= 1:
        sentences.append(f"한 주 사이에는 {plain_number(_points(low))}%에서 {plain_number(_points(high))}% 사이를 오갔습니다.")
    steps = [(abs(value - before), day, before, value) for (_, before), (day, value) in zip(week, week[1:])]
    if steps and max(steps)[0] >= .02:
        _, day, before, value = max(steps)
        sentences.append(f"가장 크게 움직인 날은 {spoken_day(day)}로, "
                         f"{plain_number(_points(before))}%에서 {plain_number(_points(value))}%가 됐습니다.")
    if view.get("previous_leader"):
        sentences.append(speak_leader_change(view["previous_leader"], view["label"]))
    others = [f"{label} {plain_number(_points(value))}%" for label, value in view.get("others") or ()]
    if others:
        sentences.append(f"같은 질문의 다른 선택지는 {', '.join(others)}입니다.")
    if view.get("meaning"):
        sentences.append(end_sentence(to_polite_text(view["meaning"])))
    sentences.extend(end_sentence(to_polite_text(text)) for text in view.get("deep") or ())
    sentences.append(f"이 질문은 {spoken_day(view['end_date'])}에 마감될 예정입니다.")
    narration = f"{lead} {' '.join(sentences)}"
    scene = _watch_scene(view, shown_stamp, kicker=f"계속 지켜보는 질문 · {view['day']}일째",
                         narration=narration, options_at=len(lead) / len(narration),
                         extra=tuple(f"해설(모델): {text}" for text in view.get("deep") or ()))
    deadline = scene.bullets[-1]
    return replace(scene, bullets=(
        f"{since} · {plain_number(_points(first))}%",
        f"한 주 범위 · {plain_number(_points(low))}~{plain_number(_points(high))}%", deadline))


def _dollars(value: float) -> str:
    """"2,330만 달러"·"1억 200만 달러". 십만 달러 아래는 버린다."""
    ten_thousands = max(10, int(round(value / 100_000)) * 10)
    hundred_millions, rest = divmod(ten_thousands, 10_000)
    if hundred_millions:
        return f"{hundred_millions}억 {rest:,}만 달러" if rest else f"{hundred_millions}억 달러"
    return f"{rest:,}만 달러"


def _versus(change: float | None) -> str:
    """지난주와 견준 말."""
    if change is None:
        return ""
    if change >= 1:
        return f"지난주의 {plain_number(change + 1)}배입니다."
    if abs(change) < .1:
        return "지난주와 비슷합니다."
    return f"지난주보다 {abs(change):.0%} {'늘었습니다' if change > 0 else '줄었습니다'}."


def _interest_scene(rows: Sequence[dict], shown_stamp: str) -> Scene:
    """한 주 동안 사람들의 관심(새로 모인 참여 규모)이 어디로 갔는지. `rows`는 `weekly.interest_trend`다."""
    lead = "이번에는 한 주 동안 사람들의 관심이 어디로 모였는지 보겠습니다. 새로 늘어난 참여 규모를 기준으로 했습니다."
    sentences = []
    for position, row in enumerate(rows):
        order = ("가장 많이 늘어난 주제는", "두 번째는", "세 번째는", "네 번째는", "다섯 번째는")[position]
        share = f" 집계한 주제 전체의 {row['share']:.0%}입니다." if position == 0 else ""
        sentences.append(" ".join(part for part in (
            f"{order} {row['theme']}, 약 {_dollars(row['added'])}입니다.{share}", _versus(row.get("change"))) if part))
    narration = f"{lead} {' '.join(sentences)}"
    top = max(max(row["added"], row.get("previous") or 0) for row in rows)
    return Scene(
        kind="interest", title="한 주의 관심 추이", kicker="관심 추이", narration=narration,
        body="\n".join(f"{row['theme']} — {_dollars(row['added'])}" for row in rows),
        # 화면 막대: 이번 주는 options, 지난주는 trend. 값은 가장 긴 막대를 1로 한 길이다.
        options=tuple((row["theme"], _dollars(row["added"]), row["added"] / top) for row in rows),
        trend=tuple((row["theme"], (row.get("previous") or 0) / top) for row in rows),
        options_at=len(lead) / len(narration), source_note=f"자료 기준 {shown_stamp}",
        evidence=tuple(f"{row['theme']}: 이번 주 {row['added']:,.0f} USD · 지난주 "
                       f"{'-' if row.get('previous') is None else format(row['previous'], ',.0f')} USD" for row in rows),
        visual_query=_VISUAL_QUERIES["general"],
    )


_WEEKDAYS = "월화수목금토일"


def _schedule_scene(items: Sequence[dict], shown_stamp: str) -> Scene:
    """다음 주 주요 일정. `items`는 날짜순의 `weekly.official_schedule` 결과다(날짜는 현지 기준)."""
    lead = "마지막으로 다음 주 주요 일정입니다."
    days: dict[str, list[str]] = {}
    for item in items:
        days.setdefault(item["date"], []).append(item["name"])
    sentences = [f"{spoken_day(day)} {_WEEKDAYS[date.fromisoformat(day).weekday()]}요일, {', '.join(names)}."
                 for day, names in days.items()]
    narration = f"{lead} {' '.join(sentences)}"
    options = tuple((item["name"], f"{int(item['date'][5:7])}.{int(item['date'][8:10]):02d} "
                                   f"({_WEEKDAYS[date.fromisoformat(item['date']).weekday()]})", 0.0)
                    for item in items)
    return Scene(
        kind="schedule", title="다음 주 주요 일정", kicker="다음 주", narration=narration,
        body="\n".join(f"{when} {name}" for name, when, _ in options), options=options,
        options_at=len(lead) / len(narration), source_note=f"자료 기준 {shown_stamp}",
        evidence=(*(f"{item['date']} {item['name']} · {item['source_name']} 공식 일정" for item in items),
                  f"일정 출처: {', '.join(dict.fromkeys(item['source_name'] for item in items))}"),
        visual_query=_VISUAL_QUERIES["general"],
    )


def build_scenario(
    snapshot: Snapshot, issues: list[dict], scripts: list[dict], *, production_date: date,
    teaser: dict | None = None,
) -> Scenario:
    """숏폼. 베팅 질문과 확률을 ID로 결합한다. 분야 합계나 홈페이지 문단을 사용하지 않는다.

    `teaser`는 크게 움직인 추적 주제 하나(`teaser_view`)다. 새 이슈 뒤에 한 줄로 선다.
    """
    if not issues or len(issues) != len(scripts):
        raise ValueError("검증된 개별 이슈 원고가 필요합니다")
    source_stamp = snapshot.summary["generated_at"]
    shown_stamp = datetime.fromisoformat(source_stamp).strftime("%m/%d %H:%M %z")
    scenes = [Scene(
        # 화면 문구도 한국어다. 예전 영문 kicker "BETTING ISSUES"는 화면에 베팅이라는
        # 말을 그대로 띄우고 있었다 — 쓰지 않기로 한 말이라 남길 이유가 없다.
        #
        # 도입은 훅이다. 예전에는 "선정한 개별 이슈 2"라는 큰 숫자 카드가 첫 화면을
        # 차지했는데, 2라는 수는 계속 볼 이유가 되지 못한다. 그 자리에 오늘의 첫
        # 질문을 띄워 바로 끌어들이고, 편수는 잔글씨 한 줄로 내린다.
        kind="intro", title=scripts[0]["headline"], kicker=f"오늘의 전망 · {production_date:%m.%d}",
        body=to_spoken_question(scripts[0]["question"]),
        narration=opening_line(len(issues), production_date),
        bullets=(f"오늘의 질문 · {len(issues)}개",),
        source_note=f"자료 기준 {shown_stamp}",
        evidence=(issues[0]["title"],),
    )]
    scenes.extend(_issue_scenes(issues, scripts, shown_stamp))
    if teaser:
        scenes.append(_teaser_scene(teaser, shown_stamp))
    scenes.append(_outro(shown_stamp))
    return Scenario(production_date.isoformat(), snapshot.generation_id, source_stamp, tuple(scenes),
                    lead_label=issues[0]["sector_label"], lead_volume=_money(issues[0]["volume24hr"]))


def _outro(shown_stamp: str) -> Scene:
    # 마무리는 짧은 고지 한 줄이다. "조건"이라는 큰 글자 카드는 자리만 차지하고
    # 아무것도 알려 주지 않았다. 화면 문구는 마무리 멘트와 같은 말을 한다.
    return Scene(kind="outro", title="확률은 예측입니다", kicker="마무리", body=CLOSING_SCREEN,
                 narration=CLOSING_LINE, source_note=f"자료 기준 {shown_stamp}")


# 숫자판에 한꺼번에 보이는 것: 한·미·일·중의 대표 지수, 환율, 10년 국채금리.
PRICE_OVERVIEW = ("kospi", "kosdaq", "sp500", "nasdaq", "nikkei", "sse", "usdkrw", "usdjpy", "usdcny", "ktb10",
                  "ust10", "jgb10", "cn10")


def _price_words(row: dict) -> tuple[str, str, str]:
    """가격 한 줄의 (지금 값, 화면 변화, 음성 문장). 이름 뒤 조사를 붙이지 않는다 — 이름마다 받침이 달라 틀리기 쉽다."""
    first, last, kind, unit = row.get("first"), row["last"], row["kind"], row.get("unit", "")
    digits = row.get("digits", 1)
    if kind == "rate":
        now, base = f"{last:.2f}%", f"{row['name']} 금리 {last:.2f}%"
    elif kind == "index":
        now = f"{last:,.2f}"
        base = f"{row['name']} {last:,.0f}" if last >= 1000 else f"{row['name']} {last:,.2f}"
    else:
        now, base = f"{last:,.{digits}f}", f"{row['name']} 환율 {last:,.{digits}f}{unit}"
    if first is None:
        return now, "–", f"{base}입니다."
    span = (date.fromisoformat(row["last_day"]) - date.fromisoformat(row["first_day"])).days
    period = "한 주" if span >= 6 else f"{span}일"
    if kind == "rate":
        moved = round((last - first) * 100)
        change = f"{moved:+d}bp"
        tail = f"{period} 사이 {abs(moved)}bp {'올랐습니다' if moved > 0 else '내렸습니다'}." if moved else f"{period} 전과 같습니다."
    elif kind == "index":
        moved = round((last / first - 1) * 100, 1)
        change = f"{moved:+.1f}%"
        tail = f"{period} 동안 {abs(moved)}% {'올랐습니다' if moved > 0 else '내렸습니다'}." if moved else f"{period} 전과 같습니다."
    else:
        moved = round(last - first, digits)
        change = f"{moved:+.{digits}f}{unit}"
        tail = (f"{period} 동안 {abs(moved)}{unit} {'올랐습니다' if moved > 0 else '내렸습니다'}." if moved
                else f"{period} 전과 같습니다.")
    return now, change, f"{base}, {tail}"


def _price_rows(prices: Sequence[dict]) -> tuple[tuple[str, str, float], ...]:
    """화면의 가격 줄. (이름, "지금  변화", 방향 -1·0·1)."""
    rows = []
    for row in prices:
        now, change, _ = _price_words(row)
        first = row.get("first")
        direction = 0.0 if first is None else float((row["last"] > first) - (row["last"] < first))
        rows.append((row["name"], f"{now}  {change}", direction))
    return tuple(rows)


def _analysis_scene(kind: str, kicker: str, title: str, sentences: Sequence[str], shown_stamp: str, *,
                    points: Sequence[str] = (), prices: Sequence[dict] = (), sentiment: Sequence[tuple] = (),
                    evidence: Sequence[str] = ()) -> Scene:
    narration = " ".join(end_sentence(text) for text in sentences)
    return Scene(
        kind=kind, title=title, kicker=kicker, narration=narration, body="\n".join(points) or title,
        bullets=tuple(points), options=_price_rows(prices),
        trend=tuple((day, float(score)) for day, score in sentiment),
        source_note=f"자료 기준 {shown_stamp}", evidence=tuple(evidence), visual_query=_VISUAL_QUERIES["general"],
    )


# 숫자판 요약에서 '움직였다'고 말할 문턱. 지수는 등락률(%), 환율은 값 대비 비율(%), 금리는 bp다.
_INDEX_CALM, _FX_CALM, _RATE_CALM = 0.5, 0.3, 3
_CURRENCY = {"원/달러": "원화", "달러/엔": "엔화", "달러/위안": "위안화"}


def _moved(row: dict) -> float | None:
    first, last = row.get("first"), row["last"]
    if first is None:
        return None
    if row["kind"] == "index":
        return round((last / first - 1) * 100, 1)
    if row["kind"] == "rate":
        return round((last - first) * 100)
    return round(last - first, row.get("digits", 1))


def _names(names: Sequence[str], after_jong: str, after_vowel: str) -> str:
    """"코스닥, S&P 500, 나스닥은" — 조사는 마지막 이름에만 붙인다."""
    return ", ".join([*names[:-1], with_particle(names[-1], after_jong, after_vowel)])


def _price_summary(rows: Sequence[dict]) -> list[str]:
    """숫자판의 대사. 줄마다 읽지 않고 증시·환율·금리의 큰 흐름만 30초 안팎으로 말한다.

    예전에는 열세 줄을 "코스피 5,242, 한 주 동안 6.6% 올랐습니다. 코스닥 …"으로 하나씩 읽어(472자) 같은 틀이 반복되고
    주목도가 떨어졌다(운영자 지시 2026-12-06: 개별 숫자는 화면이 보여 주니 요약하고, 각자 표를 보게 한다).
    가장 크게 움직인 것과 방향만 말하고, 문턱(`_INDEX_CALM` 등) 아래는 보합으로 묶는다. 숫자는 전부 화면 표와 같다.
    """
    sentences = ["먼저 한 주 시장의 큰 흐름입니다."]
    indices = [(row, _moved(row)) for row in rows if row["kind"] == "index" and _moved(row) is not None]
    if indices:
        movers = [item for item in indices if abs(item[1]) >= _INDEX_CALM]
        calm = [row["name"] for row, move in indices if abs(move) < _INDEX_CALM]
        if movers:
            big, move = max(movers, key=lambda item: abs(item[1]))
            rising = move > 0
            same = [item for item in movers if item[0] is not big and (item[1] > 0) == rising][:2]
            other = [item for item in movers if (item[1] > 0) != rising][:2]
            text = f"증시에서는 {with_particle(big['name'], '이', '가')} {abs(move)}% {'올라' if rising else '내려'} 가장 크게 움직였"
            if same:
                text += "고, " + ", ".join(f"{row['name']}도 {abs(m)}%" for row, m in same) + f" {'올랐' if rising else '내렸'}"
            sentences.append(text + "습니다.")
            if other:
                sentences.append("반면 " + ", ".join(f"{with_particle(row['name'], '은', '는')} {abs(m)}%" for row, m in other)
                                 + f" {'내렸' if rising else '올랐'}습니다.")
            if calm:
                sentences.append(f"{_names(calm, '은', '는') if len(calm) <= 4 else '나머지 지수는'} 보합권에 머물렀습니다.")
        else:
            sentences.append("증시는 대체로 보합권에 머물렀습니다.")
    currencies = [(row, _moved(row)) for row in rows if row["kind"] not in {"index", "rate"} and _moved(row) is not None]
    notable = [(row, move) for row, move in currencies
               if row.get("first") and abs(move) / row["first"] * 100 >= _FX_CALM and row["name"] in _CURRENCY]
    if notable:
        clauses = [f"{with_particle(row['name'], '이', '가')} {abs(move)}{row.get('unit', '')} {'올라' if move > 0 else '내려'} "
                   f"{with_particle(_CURRENCY[row['name']], '이', '가')} {'약세' if move > 0 else '강세'}를 보였" for row, move in notable]
        sentences.append("환율은 " + "고, ".join(clauses) + "습니다.")
    elif currencies:
        sentences.append("환율은 큰 움직임이 없었습니다.")
    rates = [(row, _moved(row)) for row in rows if row["kind"] == "rate" and _moved(row) is not None]
    if rates:
        short = {row["name"]: row["name"].removesuffix(" 10년") for row, _ in rates}
        up = [short[row["name"]] for row, move in rates if move >= _RATE_CALM]
        down = [short[row["name"]] for row, move in rates if move <= -_RATE_CALM]
        big, move = max(rates, key=lambda item: abs(item[1]))
        if (up or down) and not (up and down):
            names = up or down
            verb = "올랐" if up else "내렸"
            text = (f"금리는 {', '.join(names)} 10년물이 {'모두 ' if len(names) > 1 else ''}{verb}"
                    + (f"고, {with_particle(short[big['name']], '이', '가')} {abs(move)}bp로 가장 많이 {verb}" if len(names) > 1 else "")
                    + "습니다.")
        elif up:
            text = f"금리는 {', '.join(up)} 10년물이 오르고 {', '.join(down)} 10년물은 내렸습니다."
        else:
            text = "금리는 큰 움직임이 없었습니다."
        sentences.append(text)
    sentences.append("나라별 숫자는 화면 표에서 확인하세요.")
    return sentences


def _price_scene(prices: dict[str, dict], shown_stamp: str) -> Scene:
    """한 주의 시장 숫자판: 한·미·일·중의 대표 지수·환율·10년 국채금리. 전부 코드가 쓴다."""
    rows = [prices[key] for key in PRICE_OVERVIEW if key in prices] or list(prices.values())
    days = [row["last_day"] for row in rows]
    return _analysis_scene(
        "prices", "시장 숫자", "한 주의 지수·환율·금리", _price_summary(rows),
        shown_stamp, prices=rows,
        evidence=(f"최신 값 기준일 {min(days)} ~ {max(days)}",
                  "자료: 한국은행 ECOS, 미 재무부, 일본 재무성, 중국 ChinaBond(국채), 야후(지수·달러인덱스)",
                  *(f"{row['name']}: {row['first']} ({row['first_day']}) → {row['last']} ({row['last_day']})"
                    for row in rows)),
    )


def _market_scene(item: dict, name: str, shown_stamp: str) -> Scene:
    return _analysis_scene(
        "market", f"{name} 시장", item["headline"], [f"{name} 시장입니다.", *item["sentences"]], shown_stamp,
        points=item["points"], prices=item.get("prices") or (), sentiment=item.get("sentiment") or (),
        evidence=(f"근거: {name} 시장상황 보고서 {', '.join(item.get('dates') or [])}", "해설: 모델(보고서·감성·가격만 입력)"),
    )


_THEME_LEADS = {
    "happened": ("무슨 일이 있었나", "이번 주 가장 관심이 늘어난 흐름은 {theme}입니다. 무슨 일이 있었는지부터 보겠습니다."),
    "consensus": ("확률은 어떻게 반응했나", "참여자들의 확률은 어떻게 움직였을까요."),
    "watch": ("확인할 것", "확인할 것은 이렇습니다."),
}


def _shifts_scene(theme: dict, shown_stamp: str) -> Scene:
    """확률 변화 표: 답마다 일주일 전 → 지금과 변화 폭, 기한별 질문은 시점이 앞당겨졌는지 뒤로 밀렸는지.

    options=(이름, "이전→지금", 변화 %p), trend=(묶음 이름|판정, 묶음의 첫 줄 번호). 숫자와 판정은 코드가 계산했다.
    """
    shifts = theme["shifts"]
    options, headers = [], []
    for group in shifts["groups"]:
        headers.append((f"{group['title']}|{group['verdict']}", float(len(options))))
        options.extend((row["label"], f"{_pct(row['before'])}→{_pct(row['now'])}", row["delta"]) for row in group["rows"])
    sentences = [_THEME_LEADS["consensus"][1], *shifts["sentences"], *(theme.get("consensus") or ())]
    return Scene(
        kind="shifts", title="확률은 어떻게 움직였나", kicker=f"심층 · {theme['theme']}",
        narration=" ".join(end_sentence(text) for text in sentences),
        body="\n".join(f"{name} {change} ({delta:+g}%p)" for name, change, delta in options),
        options=tuple(options), trend=tuple(headers), bullets=tuple(theme.get("points") or ()),
        source_note=f"자료 기준 {shown_stamp}",
        evidence=("근거: 이 흐름의 예측 질문의 지금·일주일 전 확률(추적 기록)", "표의 숫자·시점 판정: 코드, 이름·묶음: 모델",
                  *(f"{group['title']}({group['kind']}) 시점 판정: {group['verdict'] or '해당 없음'}"
                    for group in shifts["groups"])),
        visual_query=_VISUAL_QUERIES["general"],
    )


def _pct(value: float) -> str:
    return f"{value * 100:.1f}".rstrip("0").rstrip(".") + "%"


def _theme_scenes(theme: dict, shown_stamp: str) -> list[Scene]:
    scenes = []
    for part, (label, lead) in _THEME_LEADS.items():
        if part == "consensus" and theme.get("shifts"):
            scenes.append(_shifts_scene(theme, shown_stamp))
            continue
        if theme.get(part):
            scenes.append(_analysis_scene(
                "theme", f"심층 · {theme['theme']}", theme["headline"] if part == "happened" else label,
                [lead.format(theme=theme["theme"]), *theme[part]], shown_stamp,
                points=theme["points"] if part in {"happened", "consensus"} else (),
                evidence=("근거: 미국·한국 시장상황 보고서, 해당 흐름의 예측 질문 확률, 공식 가격", "해설: 모델"),
            ))
    return scenes


# 롱폼의 고정 질문(운영자 승인 2026-12-13): "이번 주 확률이 가장 크게 움직인 질문은?" 매주 같은 질문으로 열어
# 첫 몇 초에 핵심 숫자를 보이고, 제목도 같은 틀로 단다 — 시청자가 다음 주 답도 궁금해하게 하는 연재 코너다.
# 이보다 작게 움직였으면 고정 질문을 세우지 않고 예전 도입으로 연다.
MOVER_MIN_POINTS = 1.0
_YES = {"", "예", "Yes", "yes"}


def weekly_mover(theme: dict | None, tracked: Sequence[dict]) -> dict | None:
    """한 주 사이 확률이 가장 크게 움직인 답. 심층 흐름의 확률 변화 표와 추적 질문의 일주일 추이에서 고른다.

    숫자는 화면(확률 변화 표·추적 카드)이 보이는 값과 같다. {"name", "before", "now", "delta"(%p), "where"}.
    """
    candidates = []
    for group in ((theme or {}).get("shifts") or {}).get("groups") or ():
        for row in group["rows"]:
            candidates.append({"name": f"{theme['theme']} {row['label']}", "before": row["before"],
                               "now": row["now"], "delta": row["delta"], "where": "심층"})
    for view in tracked:
        last = date.fromisoformat(view["points"][-1][0])
        week = [value for day, value in view["points"] if (last - date.fromisoformat(day)).days <= 7]
        if len(week) < 2:
            continue
        label = str(view.get("label") or "")
        name = view["headline"] if label in _YES else f"{view['headline']} {label}"
        candidates.append({"name": name, "before": week[0], "now": view["now"],
                           "delta": round(_points(view["now"]) - _points(week[0]), 1), "where": "추적"})
    if not candidates:
        return None
    best = max(candidates, key=lambda item: abs(item["delta"]))
    return best if abs(best["delta"]) >= MOVER_MIN_POINTS else None


def _long_opening(mover: dict | None, tracked: int, as_of: date) -> str:
    if not mover:
        return long_opening_line(tracked, as_of)
    where = "심층 분석에서" if mover["where"] == "심층" else "계속 지켜보는 질문에서"
    return (f"이번 주 확률이 가장 크게 움직인 질문은 무엇이었을까요? {week_of_month(as_of)} 집단 예측 컨센서스, "
            f"한 주 흐름입니다. 답은 {mover['name']}입니다. 일주일 사이 {_pct(mover['before'])}에서 "
            f"{_pct(mover['now'])}로 {abs(mover['delta']):g}%포인트 {'올랐' if mover['delta'] > 0 else '내렸'}습니다. "
            f"왜 움직였는지는 {where} 짚고, 시장 분석부터 차례로 보겠습니다.")


def build_long_scenario(
    summary: dict, *, tracked: Sequence[dict], interest: Sequence[dict], schedule: Sequence[dict],
    production_date: date, analysis: dict | None = None,
) -> Scenario:
    """롱폼(주 1회): 시장 숫자 → 시장별 분석 → 핵심 흐름 심층 → 추적 주제의 한 주 → 관심 추이 → 다음 주 일정
    (운영자 지시 2026-11-30, 분석 2026-12-01). 분량 제한은 없다.

    그날의 새 질문은 알리지 않는다 — 그것은 숏폼의 몫이다.
    """
    analysis = analysis or {}
    prices = analysis.get("prices") or {}
    markets = analysis.get("markets") or []
    theme = analysis.get("theme")
    if not (tracked or interest or schedule or markets):
        raise ValueError("롱폼에 담을 내용이 없습니다")
    source_stamp = summary["generated_at"]
    shown_stamp = datetime.fromisoformat(source_stamp).strftime("%m/%d %H:%M %z")
    mover = weekly_mover(theme, tracked)
    scenes = [Scene(
        kind="intro", title="한 주 흐름", kicker=week_of_month(production_date),
        body=", ".join(view["headline"] for view in tracked) or "한 주 흐름",
        narration=_long_opening(mover, len(tracked), production_date),
        # 고정 질문의 답. 도입 화면·제목·설명이 이 값을 쓴다(`render_long`, `pipeline.long_video_title`).
        metric=f"{_pct(mover['before'])}→{_pct(mover['now'])}" if mover else "",
        metric_label=mover["name"] if mover else "",
        probability=mover["delta"] if mover else None,
        source_note=f"자료 기준 {shown_stamp}",
        evidence=(f"추적 {len(tracked)} · 관심 주제 {len(interest)} · 일정 {len(schedule)}",),
    )]
    if prices:
        scenes.append(_price_scene(prices, shown_stamp))
    names = {"US": "미국", "KR": "한국", "CN": "중국", "JP": "일본", "EU": "유럽"}
    scenes.extend(_market_scene(item, names[item["market"]], shown_stamp) for item in markets)
    if theme:
        scenes.extend(_theme_scenes(theme, shown_stamp))
    scenes.extend(_deep_scene(view, position, shown_stamp) for position, view in enumerate(tracked))
    if interest:
        scenes.append(_interest_scene(interest, shown_stamp))
    if schedule:
        scenes.append(_schedule_scene(schedule, shown_stamp))
    scenes.append(_outro(shown_stamp))
    return Scenario(production_date.isoformat(), str(summary["generation_id"]), source_stamp, tuple(scenes),
                    layout="long")


def _issue_scenes(issues: list[dict], scripts: list[dict], shown_stamp: str) -> list[Scene]:
    """숏폼의 새 이슈 장면들. 해설 한 문장과 선택지 둘만 담는다."""
    scenes: list[Scene] = []
    opener_word = ""
    for index, (issue, script) in enumerate(zip(issues, scripts, strict=True)):
        if issue["id"] != script["id"]:
            raise ValueError("원고와 이벤트가 일치하지 않습니다")
        options, spoken = [], []
        evidence = [f"이벤트 질문: {issue['title']}", f"이벤트 설명: {issue['description']}"]
        # 원고 검증이 셋째 줄을 뺐을 수 있다(`highlights.REQUIRED_LABELS`). 라벨이 남은 선택지만 세운다.
        labels = {label["id"]: label for label in script["market_labels"]}
        markets = [market for market in issue["markets"] if market["id"] in labels]
        if len(markets) < min(len(issue["markets"]), 2):
            raise ValueError("개별 질문과 확률이 일치하지 않습니다")
        if len(markets) > 2:
            # 숏폼은 확률 높은 둘만 읽는다(운영자 승인 2026-11-30 — 이슈 셋이 길이 한도에 들게).
            keep = {m["id"] for m in sorted(markets, key=lambda m: -m["yes_probability"])[:2]}
            markets = [market for market in markets if market["id"] in keep]
        side = markets[0].get("side", "yes")
        for market in markets:
            label = labels[market["id"]]
            shown, probability = ((market["no"], market["no_probability"]) if side == "no"
                                  else (market["yes"], market["yes_probability"]))
            options.append((label["label"], shown, probability))
            spoken.append((label["label"], shown, market["no"], label.get("outlook")))
            evidence.append(f"시장 {market['id']}: {market['question']} / 예 {market['yes']} / 아니오 {market['no']}")
        deadline = datetime.fromisoformat(issue["end_date"].replace("Z", "+00:00"))
        end_text = deadline.strftime("%Y-%m-%d %H:%M %z")
        volume = _money(issue["volume24hr"])
        keywords = (issue.get("selection") or {}).get("keywords") or []
        evidence.append(f"표시 선택지: 유효 {issue['valid_market_count']}개 중 {len(options)}개"
                        + (" (이지선다 · 아니오가 더 많아 아니오를 세움)" if side == "no" else ""))
        evidence.extend((f"이벤트 24시간 참여 규모: {issue['volume24hr']} USD",
                         f"이벤트 종료 예정: {end_text} (개별 판정 시각과 다를 수 있음)"))
        evidence.extend(f"관련 뉴스 제목: {n['title']} / {n['url']}" for n in issue["news"] if n["id"] in script["news_ids"])
        hooked = next((n for n in issue.get("market_news", []) if n["id"] == script.get("hook_news_id")), None)
        if hooked and script.get("news_hook"):
            evidence.append(f"시의 뉴스({hooked['when']} · 같은 흐름 {hooked['coverage']}건): {hooked['title']}"
                            f" / 원문: {hooked['original']} / {hooked['source']} {hooked['url']}".rstrip())
        # 화면은 정확한 수치를, 음성은 그 수치가 뜻하는 바를 맡는다. 확인점
        # (`watch_point`)은 화면에 넣지 않고 검수 기록에만 남긴다 — 장면마다
        # 읽으면 "…확인하세요"가 네댓 번 반복되고, 말하지 않는 당부를 화면에만
        # 띄우면 보는 것과 듣는 것이 어긋난다. 고지문은 마무리에서 한 번이다.
        # 선정 이유(왜 이 이슈인가)를 먼저 말하고, 질문을 던진 뒤 확률로 답한다
        # (운영자 결정 2026-09-27: 예전 순서는 확률 → 이유였다).
        # 장면을 여는 말은 원고가 이슈마다 다르게 쓴다(`lead_in`). **확률을 읽은 뒤에는 아무 풀이도 붙이지 않는다**
        # (운영자 지시 2026-11-13: "기준에 따라 엇갈립니다" 같은 말은 뜻도 없고 틀리게 쓰였으며 기계가 쓴 글로 들린다.
        # 그 전에는 `speech.consensus_mood`가 "팽팽하게 갈립니다"·"기준에 따라 엇갈립니다"를 붙였다). 다시 넣지 않는다.
        opener = _placed(script.get("lead_in"), index, len(issues))
        if opener:
            # 원고가 장면마다 같은 이음말로 열면("이번에는 …", "이번에는 …") 둘째부터 그 말을 뗀다.
            words = opener.split()
            if words[0] == opener_word and len(words) > 3:
                opener = " ".join(words[1:])
            opener_word = words[0]
        # 여는 말 다음에 그날 실제 보도 한 문장(`news_hook`)을 넣어, 숫자를 읽기 전에 왜 지금 이 질문인지가
        # 들리게 한다(운영자 요청 2026-10-08). 맞는 기사가 없던 이슈는 예전처럼 해설로 바로 간다.
        hook = _joined(script.get("news_hook") or "")
        context = end_sentence(to_polite_text(script["context"]))
        lead = " ".join(part for part in (
            # 여는 말이 "먼저 국제유가부터 보면,"처럼 쉼표로 끝나면 마침표를 붙이지 않고 다음 문장으로 잇는다 —
            # 장면마다 짧은 평서문이 마침표로 끊기면 기계가 읽는 것처럼 들렸다(운영자 지적 2026-10-08).
            _joined(opener) if opener else transition(index, issue["sector_label"]),
            # 숏폼은 설명 한 문장만 읽는다 — 그날 보도가 있으면 보도, 없으면 해설이다.
            hook or context,
            to_spoken_question(script["question"]),
        ) if part)
        markets_line = speak_markets(issue.get("event_type", ""), script["headline"], spoken, side=side)
        narration = f"{lead} {markets_line}".strip()
        # 선택지가 화면에 뜨는 때를 확률을 말하기 시작하는 자리에 맞춘다(글자 비율).
        options_at = len(lead) / len(narration) if markets_line else 0.0
        scenes.append(Scene(
            kind="consensus", title=script["headline"], kicker=f"{index + 1:02d} · {issue['sector_label']}",
            body="\n".join(f"{label} — {'아니오' if side == 'no' else '예'} {percent}" for label, percent, _ in options),
            options=tuple(options), side=side,
            narration=narration,
            options_at=options_at,
            accent=("gold", "blue", "red")[index % 3],
            # 잔글씨는 화면에 그대로 뜬다. 예전 "종료 예정 2026-10-01 03:59 +0000"은
            # 시각 표기의 절반이 다음 줄로 넘어갔고, `+0000`은 읽는 사람에게 아무
            # 뜻도 되지 못했다. 정확한 시각과 시간대는 근거와 검수 기록에 남는다.
            # 셋째 칸은 이 질문의 주제어다("주제어 · 유가 · 원유", 운영자 요청 2026-10-08) — 무슨 이야기인지 한눈에
            # 보인다. 선정 때 주제어가 없었던 이슈만 예전처럼 표시 선택지 수를 보인다(그 수는 검수 근거에도 있다).
            bullets=(f"24시간 참여 규모 · {volume}",
                     f"종료 예정 · {deadline:%Y-%m-%d} 세계 표준시",
                     f"주제어 · {' · '.join(keywords[:3])}" if keywords
                     else f"표시 선택지 · 유효 {issue['valid_market_count']}개 중 {len(options)}개"),
            # 그림이 그날 이슈를 그리도록 원고의 그림 묘사를 붙인다(`media.attach_pictures`). 저장 배경 선택은 앞 낱말만 본다.
            visual_query=(f"{_VISUAL_QUERIES[issue['sector']]}; topic: "
                          f"{script.get('image_scene') or _SCENE_DEFAULTS[issue['sector']]}"),
            # 대표 수치는 화면이 그리는 첫 선택지와 같은 값에서 나온다 — 검수
            # 기록(`review.md`)·검수 패널·내보내기가 이 셋을 읽는다.
            metric=options[0][1], metric_label=options[0][0], probability=options[0][2],
            takeaway=script["watch_point"], source_note=f"자료 기준 {shown_stamp}",
            evidence=tuple(evidence), selection_note=issue["selection"]["reason"],
            event_id=issue["id"],
            market_ids=tuple(m["id"] for m in markets),
        ))
    return scenes
