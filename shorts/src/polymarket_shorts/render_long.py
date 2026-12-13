"""주 1회 롱폼의 가로(16:9) 영상(운영자 지시 2026-11-30).

장면은 추적 주제, 한 주의 관심 추이, 다음 주 일정이다. 추적 장면은 왼쪽에 주제 그림·제목·한 주 비교 칩, 오른쪽에
지난 30일 추이선 카드이고, 장면이 열릴 때 그 주제의 그림이 화면을 채우는 컷이 잠깐 먼저 선다. 글꼴·색·자막·추이선
계산·박자는 세로 렌더러(`render.py`)의 것을 그대로 쓴다.
"""

from __future__ import annotations

from datetime import date
from functools import lru_cache
import json
from pathlib import Path
from typing import Sequence

from PIL import Image, ImageDraw, ImageFilter

from .render import (
    _BACKDROP_BOTTOM, _BACKDROP_CENTER, _BACKDROP_TOP, _CHROME, _COLORS, CAPTION_FONT_SIZE, UNCAPTIONED,
    _beats, _bold, _caption_frame, _caption_lines, _card, _chips, _ease, _fit, _font, _glow, _ink_text, _mono,
    _phrases, _picture, _picture_band, _rgb, _scene_durations, _trend_plot, _trend_scale, _watch_beats,
    _write_captions, probe_duration,
)
from .scenario import Scenario, Scene
from .tts import Word


WIDTH, HEIGHT = 1920, 1080
LEFT, RIGHT = 80, WIDTH - 80
HEADER_Y = 56
# 왼쪽 단: 그림(16:9) → 제목 → 칩
COLUMN_RIGHT = 800
PICTURE_TOP, PICTURE_HEIGHT = 130, 405
TITLE_TOP, TITLE_BOTTOM = 555, 725
CHIPS_TOP = 752
# 오른쪽 단: 추이선 카드
CARD_LEFT, CARD_TOP, CARD_BOTTOM = 850, 150, 860
CARD_PAD = 48
PLOT_TOP, PLOT_BOTTOM = 500, 790
AXIS = 96                               # 오른쪽 눈금 글자 폭
FOOTER_Y = 878                          # 고지문과 자료 기준. 그 아래는 자막 자리다
CAPTION_BOTTOM = HEIGHT - 28
CAPTION_WIDTH = 1500
CAPTION_CHARS = 30                      # 대개 한 줄에 든다. 두 줄이면 왼쪽 아래 고지문에 닿는다
CUT_TEXT_BOTTOM = 840
# 관심 추이·일정 화면의 목록 영역
LIST_TOP, LIST_BOTTOM = 260, 860


@lru_cache(maxsize=1)
def _backdrop() -> Image.Image:
    base = Image.new("RGB", (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(base)
    for y in range(HEIGHT):
        share = y / (HEIGHT - 1)
        draw.line((0, y, WIDTH, y), fill=tuple(round(a + (b - a) * share) for a, b in zip(_BACKDROP_TOP, _BACKDROP_BOTTOM)))
    glow = Image.new("RGBA", (WIDTH // 4, HEIGHT // 4), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((60, -40, WIDTH // 4 - 60, HEIGHT // 4 + 40), fill=(*_BACKDROP_CENTER, 150))
    glow = glow.filter(ImageFilter.GaussianBlur(40)).resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC)
    return Image.alpha_composite(base.convert("RGBA"), glow).convert("RGB")


def _header(draw, font_path: Path, current: int, count: int) -> None:
    font = _mono(30, font_path)
    x = LEFT
    draw.text((x, HEADER_Y), "~/nunchi ", font=font, fill=_COLORS["muted"])
    x += draw.textlength("~/nunchi ", font=font)
    draw.text((x, HEADER_Y), "consensus", font=font, fill=_COLORS["brand"])
    x += draw.textlength("consensus", font=font) + 28
    top = HEADER_Y + 13
    for slot in range(1, count + 1):
        width = 34 if slot == current else 12
        color = _COLORS["brand"] if slot == current else (_COLORS["muted"] if slot < current else _COLORS["line"])
        draw.rounded_rectangle((x, top, x + width, top + 12), radius=6, fill=color)
        x += width + 12


def _headline(image, lines: Sequence[tuple[str, str]], font_path: Path) -> None:
    """도입·마무리의 고정 머리말. (문구, 역할)의 줄을 화면 가운데에 세운다."""
    draw = ImageDraw.Draw(image)
    bold = _bold(font_path)
    sizes = {"ink": range(100, 50, -4), "accent": range(150, 60, -4), "plain": range(60, 34, -2)}
    fitted = [(role, *_fit(draw, text, bold if role != "plain" else font_path, RIGHT - LEFT, sizes[role], 1))
              for text, role in lines]
    pitch = [round(font.size * (1.42 if role == "accent" else 1.3)) for role, font, _ in fitted]
    y = HEIGHT // 2 - sum(pitch) // 2
    for (role, font, (line,)), step in zip(fitted, pitch):
        left = (WIDTH - draw.textlength(line, font=font)) / 2
        color = _COLORS["brand"] if role == "accent" else _COLORS["ink"]
        stroke = 0 if role == "plain" else 2
        draw.text((left, y), line, font=font, fill=color, stroke_width=stroke, stroke_fill=color)
        y += step


def _watch_card(image, scene: Scene, font_path: Path, *, shown: int, reveal: float) -> None:
    """추이선은 `reveal`만큼 그리고, 오늘 확률과 변화 폭은 `shown`이 1일 때만 얹는다.

    선은 장면이 열리자마자 그려진다 — 확률을 말할 때까지 빈 눈금만 세워 두면 긴 설명을 읽는 날 화면이 15초 넘게
    멈춘다(2026-11-10 시험 영상). 숫자는 말이 닿을 때 뜬다.
    """
    draw = ImageDraw.Draw(image)
    bold = _bold(font_path)
    accent = _COLORS["brand"]
    label, percent, _ = scene.options[0]
    left, right = CARD_LEFT + CARD_PAD, RIGHT - CARD_PAD
    top = CARD_TOP + 62
    label_font, (label_line,) = _fit(draw, label, bold, right - left, range(54, 28, -2), 1)
    draw.text((left, top), label_line, font=label_font, fill=_COLORS["ink"] if shown else _COLORS["muted"])
    plot_right = right - AXIS
    size = (plot_right - left, PLOT_BOTTOM - PLOT_TOP)
    bottom, upper = _trend_scale([value for _, value in scene.trend])
    tick_font = _font(font_path, 28)
    for step, value in enumerate((upper, (upper + bottom) / 2, bottom)):
        y = PLOT_TOP + 10 + step / 2 * (size[1] - 20)
        text = f"{value:.4g}%"
        draw.text((right - draw.textlength(text, font=tick_font), y - 18), text, font=tick_font, fill=_COLORS["muted"])
    start, end = (date.fromisoformat(scene.trend[position][0]) for position in (0, -1))
    edge_font = _font(font_path, 28)
    draw.text((left, PLOT_BOTTOM + 8), f"{start:%m.%d}", font=edge_font, fill=_COLORS["muted"])
    last = f"{end:%m.%d}"
    draw.text((plot_right - draw.textlength(last, font=edge_font), PLOT_BOTTOM + 8), last, font=edge_font,
              fill=_COLORS["muted"])
    image.alpha_composite(_trend_plot(scene, size, accent, 1.0 if reveal >= 1 else _ease(reveal)), (left, PLOT_TOP))
    if not shown:
        return
    number = _font(bold, 150)
    number_y = top + 76
    draw.text((left, number_y), percent, font=number, fill=accent, stroke_width=1, stroke_fill=accent)
    draw.text((left + draw.textlength(percent, font=number) + 22, number_y + 88), _CHROME["yes"],
              font=_font(bold, 40), fill=_COLORS["muted"])
    # 직전 기록(보통 어제) 대비 %p 변화(운영자 지시 2026-11-23). 30일 흐름은 추이선과 칩이 보인다. 오르내림에 좋고
    # 나쁨이 없어 색은 하나이고 방향은 세모로 보인다. 기록이 하루뿐이면 쓰지 않는다.
    last_day = date.fromisoformat(scene.trend[-1][0])
    week = [(day, value) for day, value in scene.trend if (last_day - date.fromisoformat(day)).days <= 7]
    if len(week) < 2:
        return
    previous_day, previous = week[0]
    delta = round(round(scene.trend[-1][1] * 100, 1) - round(previous * 100, 1), 1)
    mark = "▲" if delta > 0 else "▼" if delta < 0 else "–"
    moved = f"{mark} {f'{abs(delta):.1f}'.rstrip('0').rstrip('.')}%p"
    moved_font, small = _font(bold, 68), _font(font_path, 32)
    gap = (end - date.fromisoformat(previous_day)).days
    since = "일주일 전보다" if gap == 7 else _CHROME["days_ago"].format(n=gap)
    draw.text((right - draw.textlength(since, font=small), number_y + 24), since, font=small, fill=_COLORS["muted"])
    draw.text((right - draw.textlength(moved, font=moved_font), number_y + 74), moved, font=moved_font,
              fill=_COLORS["ink"])


def _interest_screen(image, scene: Scene, font_path: Path, *, shown: int) -> None:
    """주제마다 이번 주(초록)와 지난주(회색) 참여 증가분 막대. 아직 말하지 않았으면 이름만 둔다."""
    draw = ImageDraw.Draw(image)
    bold = _bold(font_path)
    _heading(draw, scene.title, font_path)
    legend = _font(font_path, 28)
    x = RIGHT
    for word, color in (("지난주", _COLORS["muted"]), ("이번 주", _COLORS["brand"])):
        x -= round(draw.textlength(word, font=legend))
        draw.text((x, 150), word, font=legend, fill=_COLORS["ink"])
        draw.rounded_rectangle((x - 36, 156, x - 12, 180), radius=6, fill=color)
        x -= 70
    previous = dict(scene.trend)
    height = (LIST_BOTTOM - LIST_TOP) / max(1, len(scene.options))
    bar_left, bar_right = LEFT + 420, RIGHT - 330
    for position, (theme, amount, share) in enumerate(scene.options):
        y = round(LIST_TOP + position * height)
        font, (line,) = _fit(draw, theme, bold, 390, range(46, 24, -2), 1)
        _ink_text(draw, (LEFT, y, bar_left, y + round(height) - 14), line, font, _COLORS["ink"], center_x=False)
        if not shown:
            continue
        for offset, value, color in ((14, share, _COLORS["brand"]), (58, previous.get(theme, 0.0), _COLORS["muted"])):
            width = max(6, round((bar_right - bar_left) * value)) if value > 0 else 0
            if width:
                draw.rounded_rectangle((bar_left, y + offset, bar_left + width, y + offset + 34), radius=10, fill=color)
        draw.text((bar_right + 30, y + 6), amount, font=_font(bold, 46), fill=_COLORS["brand"])


def _schedule_screen(image, scene: Scene, font_path: Path, *, shown: int) -> None:
    """날짜 순의 일정 목록. 날짜는 같은 날 첫 줄에만 쓴다."""
    draw = ImageDraw.Draw(image)
    bold = _bold(font_path)
    _heading(draw, scene.title, font_path)
    height = min(112, (LIST_BOTTOM - LIST_TOP) / max(1, len(scene.options)))
    last = ""
    for position, (name, when, _) in enumerate(scene.options):
        y = round(LIST_TOP + position * height)
        draw.rounded_rectangle((LEFT, y, RIGHT, y + round(height) - 16), radius=22,
                               fill=(*_rgb(_COLORS["panel"]), 238), outline=_COLORS["line"], width=2)
        box = (LEFT + 34, y, LEFT + 300, y + round(height) - 16)
        if when != last:
            _ink_text(draw, box, when, _font(bold, 46), _COLORS["brand"], center_x=False)
            last = when
        if not shown:
            continue
        font, (line,) = _fit(draw, name, bold, RIGHT - LEFT - 360, range(46, 26, -2), 1)
        _ink_text(draw, (LEFT + 320, y, RIGHT - 30, y + round(height) - 16), line, font, _COLORS["ink"], center_x=False)


_UP, _DOWN = "#FF5C6C", "#4CC9FF"   # 국내 관례: 오름 빨강, 내림 파랑


def _price_table(draw, rows, font_path: Path, box, *, row_height: int) -> None:
    left, top, right, _ = box
    bold = _bold(font_path)
    for position, (name, value, direction) in enumerate(rows):
        y = top + position * row_height
        draw.rounded_rectangle((left, y, right, y + row_height - 12), radius=18,
                               fill=(*_rgb(_COLORS["panel"]), 238), outline=_COLORS["line"], width=2)
        _ink_text(draw, (left + 28, y, right, y + row_height - 12), name, _font(bold, 38), _COLORS["ink"],
                  center_x=False)
        font = _font(bold, 38)
        color = _UP if direction > 0 else _DOWN if direction < 0 else _COLORS["muted"]
        _ink_text(draw, (right - 28 - draw.textlength(value, font=font), y, right - 28, y + row_height - 12), value,
                  font, color, center_x=False)


def _analysis_screen(image, scene: Scene, font_path: Path, accent: str) -> None:
    """분석 장면: 왼쪽 위 제목, 핵심 세 줄, 오른쪽에 가격 표. 감성 점수가 있으면 아래에 일별 막대를 둔다."""
    draw = ImageDraw.Draw(image)
    bold = _bold(font_path)
    tag_font = _font(bold, 36)
    width = draw.textlength(scene.kicker, font=tag_font) + 48
    draw.rounded_rectangle((LEFT, 124, LEFT + width, 188), radius=14, fill=accent)
    _ink_text(draw, (LEFT, 124, LEFT + width, 188), scene.kicker, tag_font, _COLORS["on_accent"], stroke=1)
    text_right = 1120 if scene.options else RIGHT
    # 두 줄 제목이 아래 핵심 줄(408부터)에 닿지 않는 크기다.
    font, lines = _fit(draw, scene.title, bold, text_right - LEFT, range(68, 40, -4), 2)
    y = 226
    for line in lines:
        draw.text((LEFT, y), line, font=font, fill=_COLORS["ink"], stroke_width=1, stroke_fill=_COLORS["ink"])
        y += round(font.size * 1.28)
    y = 408
    for number, point in enumerate(scene.bullets, start=1):
        draw.rounded_rectangle((LEFT, y, text_right, y + 92), radius=22, fill=(*_rgb(_COLORS["panel"]), 238),
                               outline=_COLORS["line"], width=2)
        draw.text((LEFT + 30, y + 20), f"{number}", font=_font(bold, 40), fill=accent)
        point_font, (point_line,) = _fit(draw, point, bold, text_right - LEFT - 120, range(42, 22, -2), 1)
        _ink_text(draw, (LEFT + 90, y, text_right - 24, y + 92), point_line, point_font, _COLORS["ink"],
                  center_x=False)
        y += 106
    if scene.options:
        _price_table(draw, scene.options[:6], font_path, (1180, 214, RIGHT, 860), row_height=92)
    if scene.trend:
        top, bottom = 734, 802
        draw.text((LEFT, top - 4), "뉴스 분위기", font=_font(font_path, 26), fill=_COLORS["muted"])
        middle = (top + bottom) // 2 + 6
        step = min(110, (text_right - LEFT - 200) // max(1, len(scene.trend)))
        for position, (day, score) in enumerate(scene.trend[-8:]):
            x = LEFT + 200 + position * step
            height = round(min(1.0, abs(score) * 2) * 36)
            color = _UP if score > 0 else _DOWN
            draw.rectangle((x, middle - height if score > 0 else middle, x + 44,
                            middle if score > 0 else middle + height), fill=color)
            draw.text((x, bottom + 2), f"{day[5:7]}.{day[8:10]}", font=_font(font_path, 20), fill=_COLORS["muted"])


def _prices_screen(image, scene: Scene, font_path: Path) -> None:
    draw = ImageDraw.Draw(image)
    _heading(draw, scene.title, font_path)
    half = (len(scene.options) + 1) // 2
    middle = (LEFT + RIGHT) // 2
    row_height = min(120, (LIST_BOTTOM - LIST_TOP) // max(1, half))
    _price_table(draw, scene.options[:half], font_path, (LEFT, LIST_TOP, middle - 20, LIST_BOTTOM), row_height=row_height)
    _price_table(draw, scene.options[half:], font_path, (middle + 20, LIST_TOP, RIGHT, LIST_BOTTOM), row_height=row_height)


_VERDICT_MARKS = {"뒤로 밀림": ("▶ 시점 뒤로 밀림", _DOWN), "앞당겨짐": ("◀ 시점 앞당겨짐", _UP),
                  "전반 하락": ("▼ 전 기한 하락", _DOWN), "전반 상승": ("▲ 전 기한 상승", _UP),
                  "엇갈림": ("◆ 기한별 엇갈림", None), "변화 작음": ("– 변화 작음", None)}


def _shifts_screen(image, scene: Scene, font_path: Path) -> None:
    """확률 변화 표. 줄마다 `이전 → 지금`과 0을 가운데 둔 변화 막대(오른쪽 빨강·왼쪽 파랑), 묶음 머리에 시점 판정."""
    draw = ImageDraw.Draw(image)
    bold = _bold(font_path)
    _heading(draw, scene.title, font_path)
    kick = _font(bold, 28)
    width = draw.textlength(scene.kicker, font=kick) + 32
    draw.rounded_rectangle((RIGHT - width, 142, RIGHT, 184), radius=8, fill=_COLORS["brand"])
    _ink_text(draw, (RIGHT - width, 142, RIGHT, 184), scene.kicker, kick, _COLORS["on_accent"], stroke=1)
    starts = {int(index): header for header, index in scene.trend}
    biggest = max([abs(delta) for _, _, delta in scene.options] + [1.0])
    label_right, before_right, arrow_x, now_x, axis, reach, delta_x = (
        LEFT + 640, LEFT + 790, LEFT + 806, LEFT + 870, LEFT + 1300, 220, RIGHT)
    row_h, head_h = 54, 44
    y = 226
    for position, (label, change, delta) in enumerate(scene.options):
        if position in starts:
            title, _, verdict = starts[position].partition("|")
            draw.text((LEFT, y), title, font=_font(bold, 28), fill=_COLORS["muted"])
            mark, color = _VERDICT_MARKS.get(verdict, ("", None))
            if mark:
                mark_font = _font(bold, 28)
                tag_width = draw.textlength(mark, font=mark_font) + 32
                draw.rounded_rectangle((RIGHT - tag_width, y - 2, RIGHT, y + 34), radius=8,
                                       fill=color or _COLORS["line"], outline=None)
                _ink_text(draw, (RIGHT - tag_width, y - 2, RIGHT, y + 34), mark, mark_font,
                          _COLORS["on_accent"] if color else _COLORS["ink"])
            y += head_h
        before, _, after = change.partition("→")
        draw.rounded_rectangle((LEFT, y, RIGHT, y + row_h - 6), radius=10, fill=(*_rgb(_COLORS["panel"]), 238))
        font, (line,) = _fit(draw, label, bold, label_right - LEFT - 28, range(32, 22, -2), 1)
        _ink_text(draw, (LEFT + 18, y, label_right, y + row_h - 6), line, font, _COLORS["ink"], center_x=False)
        small = _font(font_path, 28)
        draw.text((before_right - draw.textlength(before, font=small), y + 7), before, font=small, fill=_COLORS["muted"])
        draw.text((arrow_x, y + 6), "→", font=small, fill=_COLORS["muted"])
        draw.text((now_x, y + 5), after, font=_font(bold, 32), fill=_COLORS["ink"])
        color = _UP if delta > 0 else _DOWN if delta < 0 else _COLORS["muted"]
        draw.line((axis, y + 4, axis, y + row_h - 10), fill=_COLORS["line"], width=2)
        length = round(reach * abs(delta) / biggest)
        if length:
            left, right = (axis, axis + length) if delta > 0 else (axis - length, axis)
            draw.rounded_rectangle((left, y + 11, right, y + row_h - 17), radius=5, fill=color)
        text = f"{delta:+g}%p"
        draw.text((delta_x - draw.textlength(text, font=_font(bold, 28)), y + 7), text, font=_font(bold, 28), fill=color)
        y += row_h


def _heading(draw, title: str, font_path: Path) -> None:
    draw.text((LEFT, 132), title, font=_font(_bold(font_path), 70), fill=_COLORS["ink"], stroke_width=1,
              stroke_fill=_COLORS["ink"])


def render_long_frame(
    scene: Scene, path: Path, *, font_path: Path, index: int, total: int, shown: int | None = None,
    reveal: float = 1.0,
) -> None:
    """도입·마무리·추적·관심 추이·일정 장면 한 장. `shown`이 0이면 말하기 전 화면이다."""
    image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _header(draw, font_path, index, total)
    note_y = FOOTER_Y
    visible = 1 if shown is None else shown
    note = _CHROME["footer"]
    if scene.kind == "intro":
        note_y = HEIGHT - 120
        # 고정 질문이 있는 주는 첫 화면에 답과 숫자를 세운다(운영자 승인 2026-12-13: 첫 몇 초에 핵심 숫자).
        _headline(image, ((("이번 주 가장 크게 움직인 확률", "plain"), (scene.metric_label, "ink"), (scene.metric, "accent"))
                          if scene.metric else
                          (("집단 예측 컨센서스", "ink"), (f"{scene.kicker} 흐름", "accent"), ("지금 시작합니다", "plain"))),
                  font_path)
    elif scene.kind == "outro":
        note_y = HEIGHT - 120
        _headline(image, ((_CHROME["close_top"], "ink"), (_CHROME["site"], "accent"),
                          (_CHROME["close_note"], "plain")), font_path)
    elif scene.kind == "prices":
        note = "자료: 한국은행 ECOS · 미 재무부 · 투자 조언 아님"
        _prices_screen(image, scene, font_path)
    elif scene.kind == "shifts":
        note = "변화는 일주일 전 확률과의 차이(%p) · 집단 예측 컨센서스 · 투자 조언 아님"
        _shifts_screen(image, scene, font_path)
    elif scene.kind in {"market", "theme"}:
        note = "시장상황 보고서(뉴스 제목 기반)를 정리한 해설 · 투자 조언 아님"
        _analysis_screen(image, scene, font_path, _COLORS["brand"])
    elif scene.kind == "interest":
        note = "막대는 한 주 동안 늘어난 참여 규모 · 집단 예측 컨센서스 · 투자 조언 아님"
        _interest_screen(image, scene, font_path, shown=visible)
    elif scene.kind == "schedule":
        note = "날짜는 현지 기준 · 자료: 각 기관 공식 일정 · 투자 조언 아님"
        _schedule_screen(image, scene, font_path, shown=visible)
    else:
        note = _CHROME["footer_trend"]
        width = COLUMN_RIGHT - LEFT
        band = _picture_band(scene.cut, (width, PICTURE_HEIGHT), False)
        title_top = TITLE_TOP
        if band:
            image.alpha_composite(band, (LEFT, PICTURE_TOP))
            draw.rounded_rectangle((LEFT, PICTURE_TOP, LEFT + width - 1, PICTURE_TOP + PICTURE_HEIGHT - 1),
                                   radius=32, outline=_COLORS["line"], width=2)
        else:
            title_top = PICTURE_TOP
        font, lines = _fit(draw, scene.title, _bold(font_path), width, range(68, 40, -4), 2)
        spacing = round(font.size * 1.3)
        y = title_top + (TITLE_BOTTOM - title_top - spacing * len(lines)) // 2
        for line in lines:
            draw.text((LEFT, y), line, font=font, fill=_COLORS["ink"], stroke_width=1, stroke_fill=_COLORS["ink"])
            y += spacing
        _chips(draw, scene.bullets, font_path, top=CHIPS_TOP, left_edge=LEFT, right_edge=COLUMN_RIGHT)
        _card(image, (CARD_LEFT, CARD_TOP, RIGHT, CARD_BOTTOM), _COLORS["brand"], font_path, tab=scene.kicker)
        _watch_card(image, scene, font_path, shown=visible, reveal=reveal)
    draw.text((LEFT, note_y), note, font=_font(font_path, 23), fill=_COLORS["muted"])
    draw.text((LEFT, note_y + 34), scene.source_note, font=_font(font_path, 22), fill=_COLORS["brand"])
    Image.alpha_composite(_backdrop().convert("RGBA"), image).convert("RGB").save(path, "PNG", compress_level=1)


@lru_cache(maxsize=1)
def _cut_veil() -> Image.Image:
    """여는 컷의 그림 위에 까는 어둠. 머리 줄과 제목·자막 쪽이 짙다."""
    veil = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(veil)
    for y in range(HEIGHT):
        draw.line((0, y, WIDTH, y), fill=(*_BACKDROP_BOTTOM, min(238, round(64 + 190 * abs(y - 380) / 560))))
    return veil


def render_cut_frame(scene: Scene, path: Path, *, font_path: Path, index: int, total: int) -> None:
    """추적 장면을 여는 컷. 그림이 화면을 채우고 코너 이름표와 제목만 선다."""
    image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _header(draw, font_path, index, total)
    bold = _bold(font_path)
    font, lines = _fit(draw, scene.title, bold, RIGHT - LEFT, range(104, 60, -4), 2)
    spacing = round(font.size * 1.25)
    top = CUT_TEXT_BOTTOM - spacing * len(lines)
    tag_font = _font(bold, 44)
    width = draw.textlength(scene.kicker, font=tag_font) + 56
    tag = ((WIDTH - width) / 2, top - 112, (WIDTH + width) / 2, top - 36)
    draw.rounded_rectangle(tag, radius=16, fill=_COLORS["brand"])
    _ink_text(draw, tag, scene.kicker, tag_font, _COLORS["on_accent"], stroke=1)
    for number, line in enumerate(lines):
        position = ((WIDTH - draw.textlength(line, font=font)) / 2, top + spacing * number)
        _glow(image, lambda layer: layer.text((position[0] + 2, position[1] + 4), line, font=font, fill=(0, 0, 0, 200),
                                              stroke_width=4, stroke_fill=(0, 0, 0, 200)), radius=6)
        ImageDraw.Draw(image).text(position, line, font=font, fill=_COLORS["ink"], stroke_width=2,
                                   stroke_fill=_COLORS["ink"])
    picture = _picture(scene.cut, (WIDTH, HEIGHT))
    base = (Image.alpha_composite(picture.convert("RGBA"), _cut_veil()) if picture
            else _backdrop().convert("RGBA"))
    Image.alpha_composite(base, image).convert("RGB").save(path, "PNG", compress_level=1)


def render_long_video(
    scenario: Scenario,
    *,
    audio_path: Path,
    scene_words: Sequence[Sequence[Word]],
    output_path: Path,
    work_dir: Path,
    font_path: Path,
    blender_bin: str,
    ffprobe_bin: str,
    narration_gain: float = 1.3,
) -> float:
    """세로 렌더러(`render.render_video`)와 같은 계약의 가로 렌더."""
    duration = probe_duration(audio_path, ffprobe_bin=ffprobe_bin) + 0.6
    scene_phrases = _phrases([scene.narration for scene in scenario.scenes], scene_words, duration,
                             phrase_chars=CAPTION_CHARS)
    scene_durations = _scene_durations(scene_phrases, duration)
    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    font = _font(font_path, CAPTION_FONT_SIZE)
    _write_captions(scene_phrases, work_dir / "phrases.srt", font_path=font_path)
    images, timeline = [], []
    cursor, merging = 0.0, None
    total = len(scenario.scenes)
    for index, (scene, seconds) in enumerate(zip(scenario.scenes, scene_durations), start=1):
        if scene.kind == "watch":
            beats = _watch_beats(scene, seconds, cut=_picture(scene.cut, (WIDTH, HEIGHT)) is not None)
        else:
            beats = [(name, hold, shown_scene, shown, 1.0) for name, hold, shown_scene, shown in _beats(scene, seconds)]
        for position, (beat, hold, display, shown, reveal) in enumerate(beats, start=1):
            frame = work_dir / f"frame-{index:02d}-{position:03d}-{beat}.png"
            if beat == "cut":
                render_cut_frame(display, frame, font_path=font_path, index=index, total=total)
            else:
                render_long_frame(display, frame, font_path=font_path, index=index, total=total,
                                  shown=shown, reveal=reveal)
            images.append({"path": str(frame.resolve()), "start": cursor, "duration": hold})
            # 추이선이 그려지는 프레임은 한 장씩 기록하지 않는다 — 검수자가 보는 것은 머무는 구간이다.
            if merging == (index, beat):
                timeline[-1]["duration"] = round(timeline[-1]["duration"] + hold, 3)
            else:
                timeline.append({"start": round(cursor, 3), "duration": round(hold, 3),
                                 "scene": scene.title, "beat": beat})
            merging = (index, beat)
            cursor += hold
    from .blender_render import compose

    subtitles = []
    spoken = (phrase for scene, group in zip(scenario.scenes, scene_phrases, strict=True)
              if scene.kind not in UNCAPTIONED for phrase in group)
    for number, phrase in enumerate(spoken, start=1):
        caption = work_dir / f"caption-{number:03d}.png"
        _caption_frame(_caption_lines(draw, phrase.text, font, CAPTION_WIDTH), caption, font_path=font_path,
                       size=(WIDTH, HEIGHT), center=WIDTH / 2, floor=CAPTION_BOTTOM)
        subtitles.append({"start": phrase.start, "end": phrase.end, "path": str(caption.resolve())})
    compose(images=images, subtitles=subtitles, audio_path=audio_path, output_path=output_path,
            work_dir=work_dir, duration=duration, blender_bin=blender_bin,
            narration_gain=narration_gain, size=(WIDTH, HEIGHT))
    output_path.with_suffix(".timeline.json").write_text(
        json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n"
    )
    return duration
