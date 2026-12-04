from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import date
from functools import lru_cache
from pathlib import Path
import subprocess
from typing import Sequence

from PIL import Image, ImageColor, ImageDraw, ImageFilter, ImageFont, ImageOps

from .scenario import Scenario, Scene
from .tts import Word, locate


WIDTH, HEIGHT = 1080, 1920
_COLORS = {
    "ink": "#F4F7FB",
    "muted": "#8E99A8",
    "panel": "#111821",
    "panel_alt": "#0D131A",
    "line": "#283444",
    "track": "#1F2935",
    "on_accent": "#06110B",
    "gold": "#FFC83D",
    "red": "#FF5C6C",
    "blue": "#4CC9FF",
    "green": "#3DDC84",
    "cyan": "#5BC8F5",
    # 강조색. 노란색(금색)은 운영자가 바꾸라고 했다(2026-10-08) — 초록 계열 하나로 숫자·번호 탭·머리를 짚는다.
    "brand": "#3DDC84",
}
# 바탕은 사진 없이 짙은 남색 한 장이다(참고: 조코딩 쇼츠, 2026-10-08). 가운데가 아주 조금 밝다.
_BACKDROP_TOP, _BACKDROP_BOTTOM, _BACKDROP_CENTER = (13, 20, 30), (9, 14, 21), (20, 31, 45)
_MONO_FONTS = (Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"), Path("C:/Windows/Fonts/consola.ttf"))

class RenderError(RuntimeError):
    pass


def find_font() -> Path:
    candidates = [
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
        Path("C:/Windows/Fonts/malgunbd.ttf"),
        Path("C:/Windows/Fonts/malgun.ttf"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise RenderError("한글 폰트가 없습니다. fonts-noto-cjk를 설치하세요")


def _font(path: Path, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(path), size=size)


# ── YouTube Shorts 안전 영역과 세로 배치 ─────────────────
# 세로 1080x1920에서 플레이어 UI가 프레임을 덮는다. 위 ~180px은 검색·내비게이션,
# 아래 ~350px은 채널명·제목·음원 바, 오른쪽 ~192px은 좋아요·댓글·공유 버튼 줄이다.
# 그 밖에 그린 것은 실제 재생 화면에서 보이지 않는다.
#
# 안전 영역을 지키느라 프레임의 아래 절반을 비워 두면 안 된다. 2026-09-23
# 산출물이 정확히 그랬다 — 그림은 위 850px까지만 있고 그 아래는 #101B20 한 색,
# 정보는 위쪽 40%에 몰리고 자막만 중간 높이에 작게 떠 있었다. 배경 사진은 이제
# 프레임 전체를 덮고(`_background`), 본문은 SAFE_BOTTOM 바로 위까지 내려오며,
# 자막은 쇼츠 관례대로 하단 1/3을 크게 차지한다. 안전 영역 아래에는 아무 글자도
# 두지 않지만 사진은 계속 흐르므로 빈 띠가 생기지 않는다.
#
# 2026-10-07 운영자 요청으로 화면 문법을 참고 영상(Solostack "GitHub 트렌딩 Top 10")에 맞췄다 — 가운데
# 정렬한 굵은 머리말, 어두운 바탕 위 네온 테두리 카드와 번호 탭, 수치 칩, 상자 자막. 예전 화면은 가는
# 글씨가 왼쪽에 붙고 사진 위에 잔글씨가 흩어져 무엇을 봐야 할지 흐렸다.
#
# 세로 순서: 꼬리표 → 제목(도입·마무리는 두 줄 머리말) → 진행 점 → 카드 → 수치 칩 → 고지 → 자막.
SAFE_TOP = 190                          # 이 위는 검색·내비게이션 구역
SAFE_BOTTOM = HEIGHT - 380              # 1540. 이 아래는 Shorts UI 구역
SAFE_LEFT = 72
SAFE_RIGHT = WIDTH - 72                 # 1008. 카드 테두리까지는 버튼 줄과 겹쳐도 된다
BODY_RIGHT = WIDTH - 202                # 878. 카드 안 내용과 칩은 버튼 줄을 피해 여기까지만 쓴다
TAG_Y = 196
TITLE_TOP, TITLE_BOTTOM = 290, 580
PROGRESS_Y = 606                        # 질문 순서 점
CARD_TOP, CARD_BOTTOM = 690, 1150       # 카드 테두리. 번호 탭은 위로 걸친다
CARD_RADIUS = 32
# 도입·마무리 머리말 묶음의 세로 가운데. 두 화면은 자막이 없어(`UNCAPTIONED`) 안전 영역 전체의 가운데에 크게 선다
# (운영자 요청 2026-10-10). 예전에는 아래 자막 자리를 비워 두느라 800에 작게 섰다.
UNCAPTIONED = ("intro", "outro")
HEADLINE_CENTER = (SAFE_TOP + SAFE_BOTTOM) // 2   # 865
HEADLINE_FOOTER_Y = SAFE_BOTTOM - 70    # 자막이 없는 화면의 고지문은 안전 영역 바닥에 붙인다
CARD_PAD = 44
BODY_TOP, BODY_BOTTOM = CARD_TOP + 48, CARD_BOTTOM - 36  # 카드 안 내용 칸
META_Y = 1176                           # 수치 칩
CHIP_HEIGHT = 108
# 선택지 한 줄 안에서 게이지가 앉는 높이(줄 높이의 비율)와 그 두께. 줄의 나머지는
# 다음 줄과의 간격이다 — 막대와 다음 줄 이름이 붙으면 둘이 한 덩어리로 보인다.
OPTION_BAR_TOP = .82
OPTION_BAR = 20
FOOTER_Y = 1302                         # 고지문과 자료 기준. 자막 바로 위다
CAPTION_MARGIN_V = HEIGHT - SAFE_BOTTOM  # 380. 자막 아래 끝을 안전 영역 바닥에 붙인다


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    """어절 경계에서 줄을 바꿔 '0회', '97.5%' 같은 수치를 한 덩어리로 남긴다."""
    lines: list[str] = []
    for paragraph in text.splitlines() or [""]:
        current = ""
        for word in paragraph.split():
            candidate = f"{current} {word}" if current else word
            if draw.textlength(candidate, font=font) <= width:
                current = candidate
                continue
            if current:
                lines.append(current)
            current = ""
            # 공백 없는 긴 원고도 누락하지 않는다. 한 어절 자체가 폭을 넘을 때만 나눈다.
            for char in word:
                if current and draw.textlength(current + char, font=font) > width:
                    lines.append(current)
                    current = ""
                current += char
        if current:
            lines.append(current)
    return lines


# 화면에 고정으로 찍히는 말.
_CHROME = {"yes": "예", "no": "아니오", "site": "nunchi.live", "brand_tag": "집단 예측 컨센서스", "list_tag": "오늘의 질문",
           "list_title": "오늘의 질문 {n}",
           "open_top": "오늘의 집단 예측", "open_low": "컨센서스 요약", "open_note": "지금 시작합니다",
           "close_top": "자세한 내용은", "close_note": "에서 확인하세요",
           "footer_options": "막대는 표시한 답의 확률 · 집단 예측 컨센서스 · 투자 조언 아님",
           "footer_trend": "선은 표시한 답의 확률 추이 · 집단 예측 컨센서스 · 투자 조언 아님",
           "days_ago": "{n}일 전보다",
           "yesterday": "어제보다",
           "footer": "집단 예측 컨센서스 · 투자 조언 아님"}
_LEADING_NUMBER = re.compile(r"^\s*(\d{1,2})\s*[·.]\s*")


def _bold(font_path: Path) -> Path:
    """같은 글꼴의 굵은 판. 머리말·숫자·칩은 굵게 쓴다(자막도 굵은 판이다, `blender_render.py`)."""
    sibling = {"NotoSansCJK-Regular.ttc": "NotoSansCJK-Bold.ttc", "malgun.ttf": "malgunbd.ttf"}.get(font_path.name)
    bold = font_path.with_name(sibling) if sibling else font_path
    return bold if bold.is_file() else font_path


def _rgb(color: str) -> tuple[int, int, int]:
    return ImageColor.getrgb(color)[:3]


def _accent(scene: Scene) -> str:
    """강조색은 하나(초록)다. 장면마다 색이 바뀌면 화면이 갈리는 것처럼 보인다(2026-10-08)."""
    return _COLORS["brand"]


@lru_cache(maxsize=1)
def _plain_backdrop() -> Image.Image:
    """짙은 남색 세로 그라데이션에 가운데가 조금 밝은 바탕."""
    base = Image.new("RGB", (WIDTH, HEIGHT))
    draw = ImageDraw.Draw(base)
    for y in range(HEIGHT):
        share = y / (HEIGHT - 1)
        draw.line((0, y, WIDTH, y), fill=tuple(round(a + (b - a) * share) for a, b in zip(_BACKDROP_TOP, _BACKDROP_BOTTOM)))
    glow = Image.new("RGBA", (WIDTH // 4, HEIGHT // 4), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((-40, 60, WIDTH // 4 + 40, HEIGHT // 4 - 60), fill=(*_BACKDROP_CENTER, 150))
    glow = glow.filter(ImageFilter.GaussianBlur(40)).resize((WIDTH, HEIGHT), Image.Resampling.BICUBIC)
    return Image.alpha_composite(base.convert("RGBA"), glow).convert("RGB")


# ── 그림 창과 여는 컷 ─────────────────────────────────────
# 질문마다 그 주제의 그림을 보인다(운영자 결정 2026-11-10, 그림은 `media.attach_pictures`가 장면에 붙인다).
# 그림은 화면 위쪽의 둥근 창 안에만 놓여 숫자·자막과 겹치지 않는다 — 그림을 화면 전체 배경으로 깔던 때는 그 위의
# 글자가 흐려져 걷어냈다(2026-10-08). 추적 장면은 창 아래쪽을 어둡게 눌러 제목을 얹고, 장면이 열릴 때 세로 그림이
# 화면을 채우는 컷을 잠깐 먼저 보인다. 그림이 없거나 읽히지 않는 추적 장면은 그림 없는 예전 화면 그대로이고,
# 목록 화면은 그런 질문의 창을 그림 없이 그린다(`_plain_band`) — 한 질문 때문에 창이 통째로 빠지지 않는다
# (운영자 지시 2026-11-11). 그림을 못 그린 날의 대체 그림은 `media.attach_pictures`가 먼저 채운다.
PICTURE_TOP = 262                       # 머리 줄 바로 아래
PICTURE_BOTTOM = 560                    # 그림 창의 아래 끝. 추적 장면에서는 제목 칸 자리다
# 목록 화면은 창만큼 목록이 아래에서 시작한다. 큰 창을 두면 펼친 줄이 좁아지는 날은 낮은 창을 쓴다(`_list_window`).
LIST_PICTURE_BOTTOM = 502
LIST_PICTURE_GAP = 28
LIST_PICTURE_ROOMY = 150                # 큰 창을 두려면 펼친 줄의 선택지 한 줄이 이만큼은 남아야 한다
# 목록에 그림 창을 두는 질문 수의 한도. 넷부터는 창을 두면 펼친 줄의 선택지 셋이 들어가지 않는다.
LIST_PICTURE_ROWS = 3
PICTURE_RADIUS = 32
CUT_SECONDS = 2.0                       # 여는 컷이 서는 시간
CUT_TEXT_BOTTOM = 1300                  # 여는 컷의 제목 아래 끝. 그 아래는 자막 자리다


@lru_cache(maxsize=32)
def _picture(path: str, size: tuple[int, int]) -> Image.Image | None:
    """그림 파일을 `size`에 꽉 차게 맞춘 것. 파일이 없거나 깨졌으면 None이다."""
    if not path:
        return None
    try:
        with Image.open(path) as image:
            return ImageOps.fit(image.convert("RGB"), size, Image.Resampling.LANCZOS)
    except (OSError, ValueError):
        return None


@lru_cache(maxsize=32)
def _picture_band(path: str, size: tuple[int, int], shaded: bool) -> Image.Image | None:
    """모서리가 둥근 그림 창. `shaded`면 제목을 얹을 아래쪽을 어둡게 누른다."""
    picture = _picture(path, size)
    if picture is None:
        return None
    band = picture.convert("RGBA")
    if shaded:
        shade = Image.new("RGBA", size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(shade)
        for y in range(size[1]):
            share = min(1.0, max(0.0, (y / size[1] - .2) / .55))
            draw.line((0, y, size[0], y), fill=(*_BACKDROP_BOTTOM, round(238 * share ** 1.15)))
        band = Image.alpha_composite(band, shade)
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=PICTURE_RADIUS, fill=255)
    band.putalpha(mask)
    return band


_KEYWORDS = "주제어 · "


@lru_cache(maxsize=16)
def _plain_band(words: str, size: tuple[int, int], font_path: Path) -> Image.Image:
    """그림 없이 그리는 창. 카드 바탕에 강조색 빛을 옅게 깔고 그 질문의 주제어를 크게 세운다."""
    band = Image.new("RGBA", size, (*_rgb(_COLORS["panel"]), 255))
    glow = Image.new("RGBA", (size[0] // 4, size[1] // 4), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((glow.width * .2, -glow.height * .5, glow.width * .8, glow.height * .9),
                                 fill=(*_rgb(_COLORS["brand"]), 46))
    band.alpha_composite(glow.filter(ImageFilter.GaussianBlur(14)).resize(size, Image.Resampling.BICUBIC))
    draw = ImageDraw.Draw(band)
    font, lines = _fit(draw, words, _bold(font_path), size[0] - 96, range(84, 38, -4), 2)
    spacing = round(font.size * 1.25)
    for row, line in enumerate(lines):
        y = (size[1] - spacing * len(lines)) / 2 + spacing * row
        _ink_text(draw, (0, y, size[0], y + spacing), line, font, _COLORS["ink"], stroke=1)
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=PICTURE_RADIUS, fill=255)
    band.putalpha(mask)
    return band


def _band_words(scene: Scene) -> str:
    """그림 없는 창에 세울 말. 그 질문의 주제어 칩이 있으면 그것, 없으면 제목이다."""
    return next((bullet.removeprefix(_KEYWORDS) for bullet in scene.bullets if bullet.startswith(_KEYWORDS)),
                scene.title)


def _place_band(image, band: Image.Image, top: int) -> None:
    image.alpha_composite(band, (SAFE_LEFT, top))
    ImageDraw.Draw(image).rounded_rectangle((SAFE_LEFT, top, SAFE_LEFT + band.width - 1, top + band.height - 1),
                                            radius=PICTURE_RADIUS, outline=_COLORS["line"], width=2)


def _shadowed_lines(image, lines: Sequence[str], font, *, top: int, spacing: int, stroke: int) -> None:
    """그림 위에 서는 가운데 정렬 제목. 흐린 그림자를 깔아 밝은 그림 위에서도 가장자리가 선다."""
    draw = ImageDraw.Draw(image)
    shadow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    placed = [((WIDTH - draw.textlength(line, font=font)) / 2, top + spacing * row) for row, line in enumerate(lines)]
    for (x, y), line in zip(placed, lines):
        shadow_draw.text((x + 2, y + 4), line, font=font, fill=(0, 0, 0, 210), stroke_width=stroke,
                         stroke_fill=(0, 0, 0, 210))
    box = shadow.getbbox()
    if box:
        box = (max(0, box[0] - 24), max(0, box[1] - 24), min(WIDTH, box[2] + 24), min(HEIGHT, box[3] + 24))
        image.alpha_composite(shadow.crop(box).filter(ImageFilter.GaussianBlur(6)), box[:2])
    for (x, y), line in zip(placed, lines):
        draw.text((x, y), line, font=font, fill=_COLORS["ink"], stroke_width=stroke, stroke_fill=_COLORS["ink"])


@lru_cache(maxsize=1)
def _cut_veil() -> Image.Image:
    """여는 컷의 그림 위에 까는 어둠. 그림의 대상이 놓이는 가운데 위쪽이 가장 옅고, 머리 줄과 제목·자막 쪽이 짙다."""
    veil = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(veil)
    for y in range(HEIGHT):
        draw.line((0, y, WIDTH, y), fill=(*_BACKDROP_BOTTOM, min(238, round(64 + 190 * abs(y - 680) / 1000))))
    return veil


def _mono(size: int, fallback: Path) -> ImageFont.FreeTypeFont:
    path = next((candidate for candidate in _MONO_FONTS if candidate.is_file()), fallback)
    return _font(path, size)


def _header(draw, font_path: Path, current: int, count: int) -> None:
    """왼쪽 위 터미널 꼴 머리("~/nunchi consensus")와 진행 점. 지금 장면은 길쭉한 점이다."""
    font = _mono(30, font_path)
    x, y = SAFE_LEFT, TAG_Y + 14
    draw.text((x, y), "~/nunchi ", font=font, fill=_COLORS["muted"])
    x += draw.textlength("~/nunchi ", font=font)
    draw.text((x, y), "consensus", font=font, fill=_COLORS["brand"])
    x += draw.textlength("consensus", font=font) + 28
    top = y + 13
    for slot in range(1, count + 1):
        width = 34 if slot == current else 12
        color = _COLORS["brand"] if slot == current else (_COLORS["muted"] if slot < current else _COLORS["line"])
        draw.rounded_rectangle((x, top, x + width, top + 12), radius=6, fill=color)
        x += width + 12


# 시세 띠(운영자 결정 2026-12-04): 고지문 아래, 자막 위의 빈 띠에 코스피·코스닥·원/달러를 한 줄로 둔다.
# 한국 관례대로 오름은 빨강, 내림은 파랑이다. 확률 화면의 색(초록)과 겹치지 않는다.
TICKER_Y, TICKER_HEIGHT = 1366, 34
_TICKER_DOWN = "#58A6FF"


def _ticker_strip(image: Image.Image, ticker: Sequence[tuple[str, str, str, int]], font_path: Path) -> None:
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((SAFE_LEFT, TICKER_Y, SAFE_RIGHT, TICKER_Y + TICKER_HEIGHT), radius=8,
                           fill=(*_rgb(_COLORS["panel_alt"]), 235), outline=_COLORS["line"], width=1)
    font, bold = _font(font_path, 22), _font(_bold(font_path), 22)
    x = SAFE_LEFT + 16
    for name, value, change, direction in ticker:
        color = _COLORS["red"] if direction > 0 else _TICKER_DOWN if direction < 0 else _COLORS["muted"]
        mark = "▲" if direction > 0 else "▼" if direction < 0 else "–"
        for text, face, fill in ((name + " ", font, _COLORS["muted"]), (value + " ", bold, _COLORS["ink"]),
                                 (f"{mark}{change}", bold, color)):
            draw.text((x, TICKER_Y + 5), text, font=face, fill=fill)
            x += draw.textlength(text, font=face)
        x += 22


def _glow(image: Image.Image, paint, *, radius: int = 14, strength: float = 1.0) -> None:
    """`paint(draw)`로 그린 것을 빛 번짐과 함께 얹는다. 흐림은 그린 자리 둘레만 한다.

    글씨에는 약하게만 쓴다(`strength`) — 번짐이 세면 글자 가장자리가 뭉개져 읽기 어렵다(운영자 지적, 2026-10-07).
    """
    layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    paint(ImageDraw.Draw(layer))
    box = layer.getbbox()
    if box is None:
        return
    pad = radius * 3
    left, top = max(0, box[0] - pad), max(0, box[1] - pad)
    right, bottom = min(image.width, box[2] + pad), min(image.height, box[3] + pad)
    piece = layer.crop((left, top, right, bottom))
    halo = piece.filter(ImageFilter.GaussianBlur(radius))
    if strength < 1:
        halo.putalpha(halo.getchannel("A").point(lambda value: round(value * strength)))
    image.alpha_composite(halo, (left, top))
    image.alpha_composite(piece, (left, top))


def _fit(draw, text: str, font_path: Path, width: int, sizes: Sequence[int], max_lines: int):
    """가장 큰 글자로 `max_lines` 줄 안에 든다. 끝까지 안 들면 글자를 버리지 않고 실패한다."""
    for size in sizes:
        font = _font(font_path, size)
        lines = _wrap(draw, text, font, width)
        if len(lines) <= max_lines:
            return font, lines
    raise RenderError("화면 텍스트가 안전 영역을 넘습니다: " + text[:70])


def _text_block(draw, text, font_path, box, *, size=48, color=None, center=False, align="left"):
    """칸 안에 글을 모두 넣는다. 한 줄도 버리지 않는다.

    `center`면 남는 세로 여백을 위아래로 나눈다 — 칸은 가장 긴 문구에 맞춰 잡고 짧은 문구는
    그 안에서 가운데 선다. `align="center"`는 줄마다 가로 가운데다.
    """
    x, y, right, bottom = box
    if not text.strip():
        return
    for candidate in range(size, 25, -2):
        font = _font(font_path, candidate)
        lines = _wrap(draw, text, font, right - x)
        spacing = round(candidate * 1.38)
        if len(lines) * spacing <= bottom - y:
            if center:
                y += (bottom - y - len(lines) * spacing) // 2
            for line in lines:
                left = x + (right - x - draw.textlength(line, font=font)) / 2 if align == "center" else x
                draw.text((left, y), line, font=font, fill=color or _COLORS["ink"])
                y += spacing
            return
    raise RenderError("화면 텍스트가 안전 영역을 넘습니다: " + text[:70])


def _headline(image, lines: Sequence[tuple[str, str]], font_path: Path, accent: str) -> None:
    """도입·마무리의 고정 머리말. (문구, 역할)의 줄을 화면 가운데 세로로 세운다.

    역할은 "ink"(흰 굵은 줄), "accent"(큰 accent 줄), "plain"(보통 굵기 흰 줄)이다.
    """
    draw = ImageDraw.Draw(image)
    bold = _bold(font_path)
    width = SAFE_RIGHT - SAFE_LEFT
    sizes = {"ink": range(116, 50, -4), "accent": range(156, 60, -4), "plain": range(72, 36, -2)}
    fitted = [(role, *_fit(draw, text, bold if role != "plain" else font_path, width, sizes[role], 1))
              for text, role in lines if text.strip()]
    pitch = [round(font.size * (1.42 if role == "accent" else 1.3)) for role, font, _ in fitted]
    y = HEADLINE_CENTER - sum(pitch) // 2
    for (role, font, (line,)), step in zip(fitted, pitch):
        left = (WIDTH - draw.textlength(line, font=font)) / 2
        if role == "accent":
            # 밑줄은 긋지 않는다(운영자 결정 2026-10-08). 색과 크기로만 짚는다.
            _glow(image, lambda layer: layer.text((left, y), line, font=font, fill=accent, stroke_width=2,
                                                  stroke_fill=accent), radius=10, strength=.3)
        else:
            stroke = 2 if role == "ink" else 0
            draw.text((left, y), line, font=font, fill=_COLORS["ink"], stroke_width=stroke, stroke_fill=_COLORS["ink"])
        y += step


def _ink_text(draw, box, text: str, font, fill, *, center_x: bool = True, stroke: int = 0) -> None:
    """글자의 실제 잉크 범위를 상자 세로 가운데에 놓는다.

    글꼴의 줄 높이로 맞추면 한글 글꼴의 큰 윗여백 때문에 글자가 상자 아래로 처진다(운영자 지적,
    2026-10-07 — 자막 상자는 위 57px·아래 6px였다).
    """
    left, top, right, bottom = box
    x0, y0, x1, y1 = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    x = left + (right - left - (x1 - x0)) / 2 - x0 if center_x else left - x0
    y = top + (bottom - top - (y1 - y0)) / 2 - y0
    draw.text((x, y), text, font=font, fill=fill, stroke_width=stroke, stroke_fill=fill)


def _title(draw, title: str, font_path: Path, *, top: int = TITLE_TOP, bottom: int = TITLE_BOTTOM) -> None:
    """이슈 장면의 제목. 굵게 두 줄까지, 칸 안에서 가운데 선다."""
    font, lines = _fit(draw, title, _bold(font_path), SAFE_RIGHT - SAFE_LEFT, range(84, 50, -4), 2)
    spacing = round(font.size * 1.3)
    y = top + (bottom - top - spacing * len(lines)) // 2
    for line in lines:
        draw.text(((WIDTH - draw.textlength(line, font=font)) / 2, y), line, font=font,
                  fill=_COLORS["ink"], stroke_width=1, stroke_fill=_COLORS["ink"])
        y += spacing


def _progress(draw, current: int, count: int, accent: str) -> None:
    """질문 몇 번째인지. 지금 질문은 길쭉한 accent 막대, 나머지는 점이다."""
    if count < 2:
        return
    widths = [56 if slot == current else 14 for slot in range(1, count + 1)]
    left = (WIDTH - sum(widths) - 14 * (count - 1)) / 2
    for slot, width in enumerate(widths, start=1):
        draw.rounded_rectangle((left, PROGRESS_Y, left + width, PROGRESS_Y + 14), radius=7,
                               fill=accent if slot <= current else _COLORS["line"])
        left += width + 14


def _card(image, box, accent: str, font_path: Path, *, tab: str = "") -> None:
    """네온 테두리 카드와 왼쪽 위에 걸친 번호 탭."""
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle(box, radius=CARD_RADIUS, fill=(*_rgb(_COLORS["panel"]), 240))
    _glow(image, lambda layer: layer.rounded_rectangle(box, radius=CARD_RADIUS, outline=accent, width=4),
          radius=16, strength=.7)
    if not tab:
        return
    font = _font(_bold(font_path), 46)
    width = draw.textlength(tab, font=font) + 56
    left, top = box[0] + 34, box[1] - 44
    draw.rounded_rectangle((left, top, left + width, top + 76), radius=16, fill=accent)
    _ink_text(draw, (left, top, left + width, top + 76), tab, font, _COLORS["on_accent"], stroke=1)


def _options_block(draw, scene: Scene, font_path: Path, accent: str, box, *, shown: int,
                   yes: str = "예") -> None:
    """선택지를 이름 + 큰 확률 + 게이지 한 줄로 그린다.

    예전 화면은 원자료 형식을 그대로 옮겨 "9월 WTI 90달러 이하: 예 99.95%,
    아니오 0.05%" 한 덩어리였다. 한쪽은 다른 쪽의 나머지이므로 화면은 확률 하나만
    크게 세우고 막대로 그 크기를 보여 준다. 보통은 '예'이고(숫자 뒤 작은 글씨), 이지선다에서 아니오가 더
    많으면 아니오다(`Scene.side`, `yes`에 그 말이 온다) — 그때는 "아니오"를 숫자 앞에 같은 크기로 세운다.

    `shown`은 지금까지 등장한 줄 수다. 아직 말하지 않은 줄도 이름(흐린 색)과 빈 게이지를
    처음부터 그려 두어, 질문을 듣는 동안 무엇을 고르는지 보이고 이미 뜬 줄이 밀리지 않는다.
    """
    x, top, right, bottom = box
    bold = _bold(font_path)
    height = (bottom - top) / max(1, len(scene.options))
    for position, (label, percent, probability) in enumerate(scene.options):
        y = top + position * height
        bar_y = y + round(height * OPTION_BAR_TOP)
        draw.rounded_rectangle((x, bar_y, right, bar_y + OPTION_BAR), radius=OPTION_BAR // 2, fill=_COLORS["track"])
        revealed = position < shown
        label_font, (label_line,) = _fit(draw, label, bold, right - x, range(38, 24, -2), 1)
        draw.text((x, y), label_line, font=label_font, fill=_COLORS["ink"] if revealed else _COLORS["muted"])
        if not revealed:
            continue
        number = _font(bold, min(120, round(height * .47)))
        number_y = y + round(height * .24)
        if scene.side == "no":
            # 아니오가 더 많아 아니오 쪽 확률을 세운 이지선다는 "아니오"를 숫자 앞에 숫자와 같은 크기로 세운다. 숫자 뒤의
            # 작은 회색 글씨로 두던 동안 "12월 31일까지 정상 수준 회복 / 94.5%"가 다수가 정상화를 기대한다는 말로
            # 읽혔다 — 실제로는 '예' 5.5%였다(운영자 지적 2026-11-14, 11/13 호르무즈 영상).
            draw.text((x, number_y), yes, font=number, fill=_COLORS["red"], stroke_width=1, stroke_fill=_COLORS["red"])
            x += draw.textlength(f"{yes} ", font=number)
            draw.text((x, number_y), percent, font=number, fill=accent, stroke_width=1, stroke_fill=accent)
            x = box[0]
        else:
            draw.text((x, number_y), percent, font=number, fill=accent, stroke_width=1, stroke_fill=accent)
            draw.text((x + draw.textlength(percent, font=number) + 18, number_y + round(number.size * .52)),
                      yes, font=_font(bold, 32), fill=_COLORS["muted"])
        filled = round((right - x) * min(1.0, max(0.0, probability)))
        if filled > OPTION_BAR:
            draw.rounded_rectangle((x, bar_y, x + filled, bar_y + OPTION_BAR), radius=OPTION_BAR // 2,
                                   fill=_COLORS["cyan"])


def _chips(draw, bullets: Sequence[str], font_path: Path, *, top: int = META_Y, left_edge: int = SAFE_LEFT,
           right_edge: int = BODY_RIGHT, height: int = CHIP_HEIGHT) -> None:
    """근거 수치를 칩으로 나눈다. "24시간 참여 규모 · 20.3K달러"는 작은 이름과 굵은 값이 된다."""
    items = [tuple(bullet.split(" · ", 1)) if " · " in bullet else ("", bullet) for bullet in bullets][:3]
    if not items:
        return
    bold = _bold(font_path)
    gap = 16
    width = (right_edge - left_edge - gap * (len(items) - 1)) / len(items)
    scale = height / CHIP_HEIGHT
    for slot, (label, value) in enumerate(items):
        left = left_edge + slot * (width + gap)
        draw.rounded_rectangle((left, top, left + width, top + height), radius=18,
                               fill=(*_rgb(_COLORS["panel_alt"]), 235), outline=_COLORS["line"], width=2)
        inner = round(width - 40)
        if label:
            small, (label_line,) = _fit(draw, label, font_path, inner, range(24, 15, -1), 1)
            draw.text((left + 20, top + round(14 * scale)), label_line, font=small, fill=_COLORS["muted"])
        value = _compact(value)
        try:
            font, lines = _fit(draw, value, bold, inner, range(round(34 * min(1, scale)), 19, -2), 1)
        except RenderError:
            font, lines = _fit(draw, value, bold, inner, range(26, 15, -2), 2)
        y = top + round(((50 if label else 24) - (12 if len(lines) == 2 else 0)
                         - (14 if len(lines) == 2 and not label else 0)) * scale)
        for line in lines:
            draw.text((left + 20, y), line, font=font, fill=_COLORS["ink"])
            y += round(font.size * 1.15)


def _compact(value: str) -> str:
    """칩 한 칸에 들게 줄인다: "2027-01-01 세계 표준시" → "2027.01.01", "유효 13개 중 3개" → "13개 중 3개"."""
    value = re.sub(r"\b(\d{4})-(\d{2})-(\d{2})\b", r"\1.\2.\3", value)
    value = re.sub(r"(\d{4}\.\d{2}\.\d{2}) (?:세계 표준시|UTC)\b", r"\1", value)
    return re.sub(r"유효 (\d+개) 중 (\d+개)", r"\1 중 \2", value)


# ── 추적 코너 화면 ─────────────────────────────────────
# 매일 이어 보는 질문은 막대 하나가 아니라 지난 30일 추이선으로 보인다(운영자 결정 2026-11-09, `corner.py`). 카드 위에는
# 오늘 확률과 어제 대비 %p 변화를(2026-11-23부터. 그 전엔 선의 첫날 대비), 아래에는 선을 둔다.
WATCH_TITLE_BOTTOM = 530                # 카드가 길어 제목 칸을 조금 줄인다
WATCH_CARD_TOP = 630
WATCH_PLOT = (890, 1066)                # 추이선이 놓이는 세로 범위
WATCH_AXIS = 86                         # 오른쪽 눈금 글자 폭
TREND_SECONDS = 1.2                     # 선이 왼쪽에서 오른쪽으로 그려지는 시간
TREND_STEPS = 36
_SUPERSAMPLE = 3                        # Pillow 선은 계단이 져서 크게 그린 뒤 줄인다


def _trend_scale(values: Sequence[float]) -> tuple[float, float]:
    """세로축 범위(퍼센트). 5 단위로 넉넉히 잡고 최소 10%포인트 폭을 둔다 — 1%포인트 흔들림이 절벽처럼 보이지 않게."""
    low, high = min(values) * 100, max(values) * 100
    bottom, top = 5 * (low // 5), 5 * -(-high // 5)
    if top - bottom < 10:
        middle = (low + high) / 2
        bottom = max(0.0, 5 * round((middle - 5) / 5))
        top = bottom + 10
    if top > 100:
        bottom, top = bottom - (top - 100), 100.0
    return max(0.0, bottom), top


def _trend_plot(scene: Scene, size: tuple[int, int], accent: str, reveal: float) -> Image.Image:
    """추이선 그림. `reveal`(0~1)만큼만 왼쪽에서부터 그린다."""
    width, height = (edge * _SUPERSAMPLE for edge in size)
    layer = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    days = [date.fromisoformat(day).toordinal() for day, _ in scene.trend]
    values = [value for _, value in scene.trend]
    bottom, top = _trend_scale(values)
    # 선 끝의 점과 그 둘레가 잘리지 않을 만큼 안쪽에 그린다.
    pad, side = 10 * _SUPERSAMPLE, 24 * _SUPERSAMPLE
    span = max(1, days[-1] - days[0])

    def place(day: float, value: float) -> tuple[float, float]:
        return (side + (day - days[0]) / span * (width - 2 * side),
                pad + (top - value * 100) / (top - bottom) * (height - 2 * pad))

    for step in range(3):
        y = pad + step / 2 * (height - 2 * pad)
        draw.line((0, y, width, y), fill=_COLORS["line"], width=_SUPERSAMPLE)
    edge = days[0] + span * reveal
    path = [place(day, value) for day, value in zip(days, values) if day <= edge]
    if len(path) < len(days):
        before, after = len(path) - 1, len(path)
        share = (edge - days[before]) / (days[after] - days[before])
        path.append(place(edge, values[before] + (values[after] - values[before]) * share))
    if len(path) > 1:
        floor = height - pad
        draw.polygon([(path[0][0], floor), *path, (path[-1][0], floor)], fill=(*_rgb(accent), 34))
        draw.line(path, fill=accent, width=7 * _SUPERSAMPLE, joint="curve")
    radius = 13 * _SUPERSAMPLE
    x, y = path[-1]
    draw.ellipse((x - radius * 1.7, y - radius * 1.7, x + radius * 1.7, y + radius * 1.7), fill=(*_rgb(accent), 70))
    draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=accent)
    return layer.resize(size, Image.Resampling.LANCZOS)


def _watch_card(image, scene: Scene, font_path: Path, accent: str, *, shown: int, reveal: float) -> None:
    """추적 장면의 카드. 추이선은 `reveal`만큼 그리고, 오늘 확률과 변화 폭은 `shown`이 1일 때만 얹는다.

    선은 장면이 열리자마자 그려진다 — 확률을 말할 때까지 빈 눈금만 세워 두면 긴 설명을 읽는 날 화면이 15초 넘게
    멈춘다(2026-11-10 시험 영상). 숫자는 말이 닿을 때 뜬다.
    """
    draw = ImageDraw.Draw(image)
    bold = _bold(font_path)
    label, percent, _ = scene.options[0]
    left, right = SAFE_LEFT + CARD_PAD, BODY_RIGHT
    top = WATCH_CARD_TOP + 58
    label_font, (label_line,) = _fit(draw, label, bold, right - left, range(40, 24, -2), 1)
    draw.text((left, top), label_line, font=label_font, fill=_COLORS["ink"] if shown else _COLORS["muted"])
    plot_left, plot_right = left, right - WATCH_AXIS
    size = (plot_right - plot_left, WATCH_PLOT[1] - WATCH_PLOT[0])
    bottom, upper = _trend_scale([value for _, value in scene.trend])
    tick_font = _font(font_path, 24)
    for step, value in enumerate((upper, (upper + bottom) / 2, bottom)):
        y = WATCH_PLOT[0] + 10 + step / 2 * (size[1] - 20)
        text = f"{value:.4g}%"
        draw.text((right - draw.textlength(text, font=tick_font), y - 16), text, font=tick_font, fill=_COLORS["muted"])
    start, end = (date.fromisoformat(scene.trend[position][0]) for position in (0, -1))
    edge_font = _font(font_path, 26)
    draw.text((plot_left, WATCH_PLOT[1] + 8), f"{start:%m.%d}", font=edge_font, fill=_COLORS["muted"])
    last = f"{end:%m.%d}"
    draw.text((plot_right - draw.textlength(last, font=edge_font), WATCH_PLOT[1] + 8), last, font=edge_font,
              fill=_COLORS["muted"])
    image.alpha_composite(_trend_plot(scene, size, accent, 1.0 if reveal >= 1 else _ease(reveal)),
                          (plot_left, WATCH_PLOT[0]))
    if not shown:
        return
    number = _font(bold, 112)
    number_y = top + 52
    draw.text((left, number_y), percent, font=number, fill=accent, stroke_width=1, stroke_fill=accent)
    draw.text((left + draw.textlength(percent, font=number) + 18, number_y + 60), _CHROME["yes"],
              font=_font(bold, 32), fill=_COLORS["muted"])
    # 직전 기록(보통 어제) 대비 %p 변화(운영자 지시 2026-11-23: 30일 전 대비 대신 어제 대비). 30일 흐름은 추이선과
    # 칩이 보인다. 오르내림에 좋고 나쁨이 없어 색은 하나이고 방향은 세모로 보인다. 기록이 하루뿐이면 쓰지 않는다.
    if len(scene.trend) < 2:
        return
    previous_day, previous = scene.trend[-2]
    delta = round(round(scene.trend[-1][1] * 100, 1) - round(previous * 100, 1), 1)
    mark = "▲" if delta > 0 else "▼" if delta < 0 else "–"
    moved = f"{mark} {f'{abs(delta):.1f}'.rstrip('0').rstrip('.')}%p"
    moved_font, small = _font(bold, 50), _font(font_path, 26)
    gap = (end - date.fromisoformat(previous_day)).days
    since = _CHROME["yesterday"] if gap == 1 else _CHROME["days_ago"].format(n=gap)
    draw.text((right - draw.textlength(since, font=small), number_y + 14), since, font=small, fill=_COLORS["muted"])
    draw.text((right - draw.textlength(moved, font=moved_font), number_y + 52), moved, font=moved_font,
              fill=_COLORS["ink"])


# ── 본론 목록 화면 ─────────────────────────────────────
# 질문마다 화면을 통째로 갈아 끼우면 2분 남짓한 영상에서 화면이 네다섯 번 바뀌어 집중이 끊겼다(운영자 지적
# 2026-10-08). 본론은 질문 전체가 놓인 목록 한 장이고, 지금 말하는 질문만 드롭다운처럼 아래로 펼쳐져 선택지·
# 확률을 보인다. 앞 질문은 접히며 대표 확률 배지만 남는다. 화면 전환은 시작 → 목록 → 마무리 두 번뿐이다.
LIST_TOP = 330                          # 목록 첫 줄 위
LIST_BOTTOM = FOOTER_Y - 18             # 목록 마지막 줄 아래 한계
ROW_HEIGHT = 108                        # 접힌 줄
ROW_GAP = 16
OPTION_ROW = 176                        # 펼친 줄 안 선택지 한 줄
LIST_CHIPS = 96
DROP_SECONDS = .4                       # 펼침·접힘에 쓰는 시간(12프레임)
DROP_STEPS = 12


def _expanded_height(scene: Scene, option_row: int = OPTION_ROW, chips: bool = True) -> int:
    return ROW_HEIGHT + len(scene.options) * option_row + (LIST_CHIPS + 20 if chips and scene.bullets else 0) + 16


def _list_window(scenes: Sequence[Scene], font_path: Path) -> tuple[int, list[Image.Image] | None]:
    """목록 첫 줄의 위와 질문별 그림 창.

    질문이 많거나 그림이 하나도 없으면 창을 두지 않는다. 그림이 있는 질문과 없는 질문이 섞이면 없는 질문의 창은
    그림 없이 그린다 — 질문에 따라 창이 생겼다 없어졌다 하면 목록이 위아래로 흔들리고, 한 질문 때문에 다른
    질문의 그림까지 빼면 그날 화면이 통째로 밋밋해진다.
    """
    if len(scenes) > LIST_PICTURE_ROWS or all(_picture(scene.picture, (8, 8)) is None for scene in scenes):
        return LIST_TOP, None
    option_row, chips = _list_layout(scenes, PICTURE_BOTTOM + LIST_PICTURE_GAP)
    bottom = PICTURE_BOTTOM if chips and option_row >= LIST_PICTURE_ROOMY else LIST_PICTURE_BOTTOM
    size = (SAFE_RIGHT - SAFE_LEFT, bottom - PICTURE_TOP)
    return bottom + LIST_PICTURE_GAP, [
        _picture_band(scene.picture, size, False) or _plain_band(_band_words(scene), size, font_path)
        for scene in scenes]


def _list_layout(scenes: Sequence[Scene], top: int = LIST_TOP) -> tuple[int, bool]:
    """펼친 줄의 선택지 줄 높이와 칩을 둘지. 질문이 많아 넘치면 선택지 줄을 줄이고, 그래도 넘치면 칩을 뺀다.

    `top`은 목록 첫 줄의 위다. 그림 창이 있으면 그만큼 내려온다.
    """
    budget = LIST_BOTTOM - top - ROW_GAP * (len(scenes) - 1) - ROW_HEIGHT * (len(scenes) - 1)
    widest = max(scenes, key=lambda scene: len(scene.options))
    for chips in (True, False):
        for option_row in range(OPTION_ROW, 119, -4):
            if _expanded_height(widest, option_row, chips) <= budget:
                return option_row, chips
    return 120, False


def _row_content(scene: Scene, *, font_path: Path, accent: str, shown: int, yes: str, option_row: int,
                 chips: bool) -> Image.Image:
    """펼친 줄의 속(선택지·칩)을 따로 그린다. 펼치는 동안 위에서부터 잘라 보인다."""
    width = SAFE_RIGHT - SAFE_LEFT
    height = _expanded_height(scene, option_row, chips) - ROW_HEIGHT
    layer = Image.new("RGBA", (width, max(1, height)), (0, 0, 0, 0))
    draw = ImageDraw.Draw(layer)
    if scene.options:
        _options_block(draw, scene, font_path, accent,
                       (CARD_PAD, 0, BODY_RIGHT - SAFE_LEFT, len(scene.options) * option_row), shown=shown, yes=yes)
    if chips and scene.bullets:
        _chips(draw, scene.bullets, font_path, top=len(scene.options) * option_row + 10, left_edge=CARD_PAD,
               right_edge=BODY_RIGHT - SAFE_LEFT, height=LIST_CHIPS)
    return layer


def render_list_frame(
    scenes: Sequence[Scene],
    path: Path,
    *,
    font_path: Path,
    active: int,
    previous: int | None,
    progress: float,
    shown: int | None,
    leading: int = 1,
    trailing: int = 1,
    ticker: Sequence[tuple[str, str, str, int]] = (),
) -> None:
    """본론 목록 한 장. `active` 줄이 `progress`(0~1)만큼 펼쳐지고 `previous` 줄은 그만큼 접힌다.

    `leading`은 목록 앞에 선 장면 수(도입), `trailing`은 뒤에 선 장면 수(추적 예고와 마무리)다. 머리의 진행 점이 영상 전체에서의 자리를 가리키게 한다.
    질문마다 그림이 있으면 목록 위에 지금 질문의 그림 창을 두고, 질문이 바뀌는 동안 앞 그림에서 새 그림으로 녹인다.
    """
    chrome = _CHROME
    scene = scenes[active]
    accent = _accent(scene)
    image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _header(draw, font_path, active + leading + 1, len(scenes) + leading + trailing)
    eased = _ease(progress)
    y, bands = _list_window(scenes, font_path)
    option_row, chips = _list_layout(scenes, y)
    if bands:
        _place_band(image, bands[active] if previous is None or eased >= 1
                    else Image.blend(bands[previous], bands[active], eased), PICTURE_TOP)
    for number, row in enumerate(scenes):
        row_accent = _accent(row)
        full = _expanded_height(row, option_row, chips)
        if number == active:
            height = ROW_HEIGHT + (full - ROW_HEIGHT) * eased
        elif number == previous:
            height = ROW_HEIGHT + (full - ROW_HEIGHT) * (1 - eased)
        else:
            height = ROW_HEIGHT
        box = (SAFE_LEFT, round(y), SAFE_RIGHT, round(y + height))
        is_active = number == active
        draw.rounded_rectangle(box, radius=26, fill=(*_rgb(_COLORS["panel"]), 238 if is_active else 214))
        if is_active:
            _glow(image, lambda layer: layer.rounded_rectangle(box, radius=26, outline=row_accent, width=4),
                  radius=14, strength=.6)
        else:
            draw.rounded_rectangle(box, radius=26, outline=_COLORS["line"], width=2)
        # 줄 머리: 번호 탭 · 제목 · (설명을 마친 질문은) 대표 확률
        tab_font = _font(_bold(font_path), 34)
        tab = f"Q{number + 1}"
        tab_width = draw.textlength(tab, font=tab_font) + 34
        tab_box = (SAFE_LEFT + 24, box[1] + 26, SAFE_LEFT + 24 + tab_width, box[1] + ROW_HEIGHT - 26)
        draw.rounded_rectangle(tab_box, radius=12, fill=row_accent if is_active or number < active else _COLORS["line"])
        _ink_text(draw, tab_box, tab, tab_font, _COLORS["on_accent"] if is_active or number < active else _COLORS["muted"])
        badge = row.metric if number < active and row.metric else ""
        badge_font = _font(_bold(font_path), 40)
        badge_width = draw.textlength(badge, font=badge_font) if badge else 0
        title_left = tab_box[2] + 22
        title_right = (BODY_RIGHT if box[1] > 1000 else SAFE_RIGHT - 32) - (badge_width + 24 if badge else 0)
        title_font, (title_line,) = _fit(draw, row.title, _bold(font_path), title_right - title_left,
                                         range(42, 24, -2), 1)
        _ink_text(draw, (title_left, box[1], title_right, box[1] + ROW_HEIGHT), title_line, title_font,
                  _COLORS["ink"] if is_active or number < active else _COLORS["muted"], center_x=False)
        if badge:
            _ink_text(draw, (title_right + 24, box[1], title_right + 24 + badge_width, box[1] + ROW_HEIGHT),
                      badge, badge_font, row_accent, center_x=False)
        # 펼친 속
        inner = round(height - ROW_HEIGHT)
        if inner > 2 and (is_active or number == previous):
            content = _row_content(scene if is_active else row, font_path=font_path, accent=row_accent,
                                   shown=(len(row.options) if shown is None else shown) if is_active else len(row.options),
                                   yes=chrome["no" if (scene if is_active else row).side == "no" else "yes"],
                                   option_row=option_row, chips=chips)
            image.alpha_composite(content.crop((0, 0, content.width, min(inner, content.height))),
                                  (SAFE_LEFT, box[1] + ROW_HEIGHT))
        y += height + ROW_GAP

    draw.text((SAFE_LEFT, FOOTER_Y), chrome["footer_options"], font=_font(font_path, 23), fill=_COLORS["muted"])
    draw.text((SAFE_LEFT, FOOTER_Y + 34), scene.source_note, font=_font(font_path, 22), fill=accent)
    if ticker and scene.kind not in UNCAPTIONED:
        _ticker_strip(image, ticker, font_path)
    framed = Image.alpha_composite(_plain_backdrop().convert("RGBA"), image).convert("RGB")
    framed.save(path, "PNG", compress_level=1)


def render_frame(
    scene: Scene,
    path: Path,
    *,
    font_path: Path,
    index: int,
    total: int,
    shown: int | None = None,
    reveal: float = 1.0,
    ticker: Sequence[tuple[str, str, str, int]] = (),
) -> None:
    """`reveal`은 추적 장면의 추이선이 그려진 정도(0~1)다. 그 장면의 `shown`은 오늘 확률을 띄울지(0·1)다."""
    chrome = _CHROME
    accent = _accent(scene)
    image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    number = _LEADING_NUMBER.match(scene.kicker)
    _header(draw, font_path, index, total)
    card = (SAFE_LEFT, CARD_TOP, SAFE_RIGHT, CARD_BOTTOM)
    inner = (SAFE_LEFT + CARD_PAD, BODY_TOP, BODY_RIGHT, BODY_BOTTOM)

    if scene.kind == "intro":
        # 도입과 마무리는 그날 내용과 무관하게 늘 같은 화면이다(운영자 결정 2026-10-07). 내용은 이슈 장면이 맡는다.
        _headline(image, ((chrome["open_top"], "ink"), (chrome["open_low"], "accent"), (chrome["open_note"], "plain")),
                  font_path, accent)
    elif scene.kind == "outro":
        _headline(image, ((chrome["close_top"], "ink"), (chrome["site"], "accent"), (chrome["close_note"], "plain")),
                  font_path, accent)
    elif scene.kind == "watch" and scene.trend and scene.options:
        band = _picture_band(scene.picture, (SAFE_RIGHT - SAFE_LEFT, PICTURE_BOTTOM - PICTURE_TOP), True)
        if band:
            _place_band(image, band, PICTURE_TOP)
            font, lines = _fit(draw, scene.title, _bold(font_path), band.width - 72, range(72, 46, -4), 2)
            spacing = round(font.size * 1.25)
            _shadowed_lines(image, lines, font, top=PICTURE_BOTTOM - 34 - spacing * len(lines),
                            spacing=spacing, stroke=1)
        else:
            _title(draw, scene.title, font_path, bottom=WATCH_TITLE_BOTTOM)
        _card(image, (SAFE_LEFT, WATCH_CARD_TOP, SAFE_RIGHT, CARD_BOTTOM), accent, font_path,
              tab=scene.kicker)
        _watch_card(image, scene, font_path, accent, shown=1 if shown is None else shown, reveal=reveal)
        _chips(draw, scene.bullets, font_path)
    else:
        _title(draw, scene.title, font_path)
        if number and total > 2:
            _progress(draw, int(number[1]), total - 2, accent)
        _card(image, card, accent, font_path, tab=f"Q{int(number[1])}" if number else "")
        if scene.options:
            _options_block(draw, scene, font_path, accent, inner,
                           shown=len(scene.options) if shown is None else shown,
                           yes=chrome["no" if scene.side == "no" else "yes"])
        else:
            _text_block(draw, scene.body, font_path, inner, size=62, center=True)
        _chips(draw, scene.bullets, font_path)

    footer = HEADLINE_FOOTER_Y if scene.kind in UNCAPTIONED else FOOTER_Y
    note = "footer_trend" if scene.kind == "watch" and scene.trend else "footer_options" if scene.options else "footer"
    draw.text((SAFE_LEFT, footer), chrome[note], font=_font(font_path, 23), fill=_COLORS["muted"])
    draw.text((SAFE_LEFT, footer + 34), scene.source_note, font=_font(font_path, 22), fill=accent)
    if ticker and scene.kind not in UNCAPTIONED:
        _ticker_strip(image, ticker, font_path)
    framed = Image.alpha_composite(_plain_backdrop().convert("RGBA"), image).convert("RGB")
    framed.save(path, "PNG", compress_level=1)


def render_cut_frame(scene: Scene, path: Path, *, font_path: Path, index: int, total: int) -> None:
    """추적 장면을 여는 컷. 세로 그림이 화면을 채우고 코너 이름표와 제목만 선다."""
    image = Image.new("RGBA", (WIDTH, HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    _header(draw, font_path, index, total)
    bold = _bold(font_path)
    font, lines = _fit(draw, scene.title, bold, SAFE_RIGHT - SAFE_LEFT, range(104, 60, -4), 2)
    spacing = round(font.size * 1.25)
    top = CUT_TEXT_BOTTOM - spacing * len(lines)
    tag_font = _font(bold, 44)
    width = draw.textlength(scene.kicker, font=tag_font) + 56
    tag = ((WIDTH - width) / 2, top - 112, (WIDTH + width) / 2, top - 36)
    draw.rounded_rectangle(tag, radius=16, fill=_accent(scene))
    _ink_text(draw, tag, scene.kicker, tag_font, _COLORS["on_accent"], stroke=1)
    _shadowed_lines(image, lines, font, top=top, spacing=spacing, stroke=2)
    picture = _picture(scene.cut, (WIDTH, HEIGHT))
    base = (Image.alpha_composite(picture.convert("RGBA"), _cut_veil()) if picture
            else _plain_backdrop().convert("RGBA"))
    Image.alpha_composite(base, image).convert("RGB").save(path, "PNG", compress_level=1)


def probe_duration(audio_path: Path, *, ffprobe_bin: str) -> float:
    command = [
        ffprobe_bin, "-v", "error", "-show_entries", "format=duration",
        "-of", "json", str(audio_path),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode:
        raise RenderError(f"ffprobe 실패: {(result.stderr or result.stdout)[-500:]}")
    try:
        return float(json.loads(result.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError) as exc:
        raise RenderError("오디오 길이를 읽지 못했습니다") from exc


# 자막은 하단 1/3에 두고 libass FontSize=56과 같은 글자 크기를 유지한다.
CAPTION_FONT_SIZE = 56
# 자막은 화면 가운데에 선다. 오른쪽 좋아요·댓글 버튼 줄을 피하는 여백을 왼쪽에도
# 똑같이 둔다 — 왼쪽만 72로 두면 자막 상자의 가운데가 59px 왼쪽으로 쏠린다.
CAPTION_MARGIN_R = 190                  # 오른쪽 좋아요·댓글 버튼 줄
CAPTION_MARGIN_L = CAPTION_MARGIN_R
# 자막은 렌더가 Pillow로 그린다(`_caption_frame`). Blender text 스트립은 한글 글꼴의 큰 윗여백 때문에 글자 위치를
# 맞추기 어려웠다(상자를 쓰던 때 위 57px·아래 6px). 줄바꿈 폭은 `CAPTION_FONT_SIZE`로 잰다.
CAPTION_RENDER_SIZE = 50
# 줄바꿈은 우리가 어절 경계에서 넣고 libass는 그대로 그린다(WrapStyle=2). libass는
# 한글도 중국어·일본어처럼 아무 글자에서나 끊어서, "10월 금리 변동 없음과"가
# "…없" / "음과 …"로 갈라졌다. 합성 볼드가 측정보다 넓어질 수 있어 여유를 둔다.
CAPTION_WIDTH = round((WIDTH - CAPTION_MARGIN_L - CAPTION_MARGIN_R) * .92)


# 자막은 자기 첫 단어보다 이만큼 먼저 뜬다.
CAPTION_LEAD = 0.05
# 장면이 바뀔 때는 더 일찍 넘긴다. tts가 넓혀 둔 장면 경계 쉼의 뒤쪽 이만큼이
# 새 화면 위에서 흐르므로, 화면이 먼저 자리를 잡은 뒤에 말이 시작된다.
SCENE_LEAD = 0.55
# 한 자막에 담는 글자 수. 커진 자막(CAPTION_FONT_SIZE)에서 두 줄에 들어가는 양이다.
# 자막을 가운데로 옮기며 폭이 좁아져(752→644px) 26에서 24로 줄였다 — 그대로 두면 세 줄이 네 배로 는다.
_PHRASE_CHARS = 24
_SENTENCE_END = (".", "?", "!")
# 끊기 좋은 자리와 나쁜 자리. 쉼표는 말하는 사람이 이미 쉬는 자리이고 연결어미
# ("…다르니")도 한 마디가 끝나는 자리다. 반대로 "…와·…과·…의"는 다음 말에 붙는
# 조사라 그 뒤에서 끊으면 "숫자와" / "함께"처럼 한 덩어리가 갈라진다.
_CLAUSE_END = re.compile(r"(?:니|고|며|면|서|는데|지만)$")
_BINDING_END = ("와", "과", "의")

# ── 움직임 ─────────────────────────────────────────────
# 정지 카드를 20초씩 그대로 세워 두면 화면이 멈춘 것처럼 보인다. 움직임은 셋뿐이고
# 전부 기존 렌더 경로 안에서 만든다 — 새 입력도, 새 의존성도, 새 네트워크도 없다.
#
# 1. 수치 카운트업: 큰 숫자가 0에서 제자리까지 차오른다. 정지 PNG 여러 장일 뿐이다.
# 2. 선택지의 순차 등장: 선택지 줄이 말의 순서대로 하나씩 쌓이고, 새로 뜬 줄의
#    숫자가 차오른다. 자리는 처음부터 잡혀 있어 이미 뜬 줄이 밀리지 않는다.
# 3. 프레임 전체의 느린 흐름: 가장자리를 조금 잘라 내고 그 안에서 천천히 움직인다.
COUNTUP_SECONDS = 1.0
# 영상 한 프레임(30fps)마다 한 장이다 — 8장(0.09초 간격)이던 때는 막대가 계단처럼 튀었다(운영자 지적,
# 2026-10-07). 처음에 빠르고 끝에서 느려지게(ease-out) 차오른다.
COUNTUP_STEPS = 30
# 카운트업이 끝난 뒤에도 제자리 숫자가 머물 시간이 남아야 한다.
COUNTUP_MIN_BEAT = 1.4
# 화면 이미지의 크기와 위치는 고정한다(운영자 결정 2026-09-27). 예전에는 정지 장면을
# 가장자리 8px 안에서 ±7px 흘렸는데, 화면 틀이 움직이는 것처럼 보였다.
_METRIC_NUMBER = re.compile(r"(\d+(?:\.\d+)?)(%?)$")


@dataclass(frozen=True)
class Phrase:
    """화면에 한 번에 뜨는 자막 한 덩어리."""

    start: float
    end: float
    text: str


def _phrases(
    narrations: Sequence[str], scenes: Sequence[Sequence[Word]], duration: float,
    *, phrase_chars: int = _PHRASE_CHARS,
) -> tuple[tuple[Phrase, ...], ...]:
    """장면 원고를 실제 단어 경계에 맞춰 자막 문구로 나눈다.

    시각은 전부 edge-tts가 보고한 단어 구간에서 온다 — 긴 문장을 구절로 쪼갤 때
    글자 수로 시간을 배분하던 추정이 없다. 그 추정은 문장 뒤 쉼(약 0.86초)까지
    포함한 창을 나눠서 분할점이 늘 뒤로 밀렸고, 뒷 구절이 말보다 0.4~1.0초 늦게
    떴다. 앞 구절은 그만큼 더 남아 다음 구절의 음성과 겹쳤다.

    문구는 자기 첫 단어보다 CAPTION_LEAD(장면의 첫 문구는 SCENE_LEAD)만큼 먼저
    떠서 다음 문구가 뜰 때까지 남는다. 그래서 빈틈도 겹침도 생기지 않는다.
    """
    marked: list[tuple[float, str]] = []
    counts: list[int] = []
    for narration, words in zip(narrations, scenes, strict=True):
        starts = locate(narration, words)
        # 한 단어가 차지하는 원고 구간은 다음 단어 직전까지다. 사이의 문장부호는 앞
        # 단어에 붙어 화면에 그대로 남고, 공백과 줄바꿈만 한 칸으로 줄어든다.
        ends = starts[1:] + [len(narration)]

        def text_of(first: int, last: int, starts=starts, ends=ends, narration=narration) -> str:
            return re.sub(r"\s+", " ", narration[starts[first]:ends[last]]).strip()

        def breakable(at: int, starts=starts, words=words, narration=narration) -> bool:
            """다음 단어와 사이에 공백이 있는가.

            edge-tts는 한 어절도 여러 단어로 돌려준다 — "25bp"가 "25"와 "bp"로
            나뉘어 왔다. 그 사이에서 자막을 끊으면 화면에 "…금리 25"와
            "bp 인상,"이 따로 뜬다.
            """
            between = narration[starts[at] + len(words[at].text):starts[at + 1]]
            return bool(re.search(r"\s", between))

        # 먼저 문장으로 끊는다. 한 문장이 한 문구로 다 들어가면 그대로 띄운다.
        sentences: list[list[int]] = []
        sentence: list[int] = []
        for index in range(len(words)):
            sentence.append(index)
            if text_of(index, index).endswith(_SENTENCE_END):
                sentences.append(sentence)
                sentence = []
        if sentence:
            sentences.append(sentence)

        groups: list[list[int]] = []
        for sentence in sentences:
            length = len(text_of(sentence[0], sentence[-1]))
            parts = max(1, -(-length // phrase_chars))
            if parts == 1 or len(sentence) < parts:
                groups.append(sentence)
                continue
            # 긴 문장은 균등하게 나눈다. 앞에서부터 한도까지 채우면 꼬리에
            # "분위기입니다." 한 조각만 남아 화면에 글자 몇 개가 덩그러니 뜬다.
            budget = length / parts
            group, cut = [], budget
            for index in sentence:
                group.append(index)
                if index == sentence[-1] or not breakable(index):
                    continue
                so_far = len(text_of(sentence[0], index))
                tail = text_of(group[0], index)
                if tail.endswith(_BINDING_END):
                    continue
                # 쉼표·연결어미는 말하는 사람이 이미 쉬는 자리다. 한도에 조금 못
                # 미쳐도 거기서 끊는 편이 "…전망일 뿐, 정해진"보다 자연스럽다.
                at_pause = ((tail.endswith(",") or _CLAUSE_END.search(tail))
                            and so_far >= cut - budget * .4)
                if so_far >= cut or at_pause:
                    groups.append(group)
                    group, cut = [], max(cut, so_far) + budget
            if group:
                groups.append(group)
        counts.append(len(groups))
        for position, group in enumerate(groups):
            lead = SCENE_LEAD if position == 0 else CAPTION_LEAD
            marked.append((max(0.0, words[group[0]].start - lead),
                           text_of(group[0], group[-1])))

    for (previous, _), (following, _) in zip(marked, marked[1:]):
        if following <= previous:
            raise RenderError("연속 음성에서 찾은 자막 시작 시각이 겹칩니다")
    stops = [start for start, _ in marked[1:]] + [duration]

    phrases: list[tuple[Phrase, ...]] = []
    position = 0
    for count in counts:
        phrases.append(tuple(
            Phrase(marked[position + n][0], stops[position + n], marked[position + n][1])
            for n in range(count)
        ))
        position += count
    return tuple(phrases)


def _scene_durations(scenes: Sequence[Sequence[Phrase]], duration: float) -> list[float]:
    """장면은 자기 첫 자막이 뜨는 순간 바뀐다 — 화면과 글자가 같이 넘어간다."""
    starts = [0.0] + [scene[0].start for scene in scenes[1:]]
    return [stop - start for start, stop in zip(starts, starts[1:] + [duration])]


def _caption_lines(draw, text: str, font: ImageFont.FreeTypeFont, width: int = CAPTION_WIDTH) -> list[str]:
    """자막 한 덩어리를 폭에 맞추되 줄 길이를 고르게 나눈다.

    앞줄을 끝까지 채우면 "…전망일" / "뿐," 처럼 뒷줄에 한 어절만 남는다. 줄 수가
    늘지 않는 선까지 폭을 좁혀 보면 같은 줄 수로 가장 고르게 나뉜 자리가 나온다.
    """
    lines = _wrap(draw, text, font, width)
    narrow = width
    while len(lines) > 1 and narrow > 160:
        candidate = _wrap(draw, text, font, narrow - 20)
        if len(candidate) != len(lines):
            break
        narrow -= 20
        lines = candidate
    return lines


# 단위가 붙은 수치만 짚는다. 날짜("10월 7일")·연도("2027년")까지 칠하면 강조가 흩어진다.
_HIGHLIGHT = re.compile(r"[0-9][0-9,.]*\s?(?:%(?:포인트)?|포인트|달러|원|엔|위안|유로|bp|bps|배|회)")


def _caption_frame(lines: Sequence[str], path: Path, *, font_path: Path, size: tuple[int, int] = (WIDTH, HEIGHT),
                   center: float = CAPTION_MARGIN_L + (WIDTH - CAPTION_MARGIN_L - CAPTION_MARGIN_R) / 2,
                   floor: int = SAFE_BOTTOM) -> None:
    """자막 한 덩어리를 화면 크기 투명 PNG로 그린다. 아래 끝은 안전 영역 바닥이다.

    상자 없이 굵은 흰 글씨에 숫자만 강조색(초록)으로 짚는다(참고: 조코딩 쇼츠, 2026-10-08). 바탕이 짙은 남색 한 장이라
    상자가 없어도 읽히고, 옅은 그림자로 가장자리만 세운다.
    """
    image = Image.new("RGBA", size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    font = _font(_bold(font_path), CAPTION_RENDER_SIZE)
    pitch = round(CAPTION_RENDER_SIZE * 1.42)
    bottom = (len(lines) - 1) * pitch + draw.textbbox((0, 0), lines[-1], font=font)[3]
    y = floor - bottom
    shadow = Image.new("RGBA", image.size, (0, 0, 0, 0))
    shadow_draw = ImageDraw.Draw(shadow)
    for line in lines:
        x = center - draw.textlength(line, font=font) / 2
        shadow_draw.text((x + 2, y + 3), line, font=font, fill=(0, 0, 0, 170))
        cursor = 0
        for match in _HIGHLIGHT.finditer(line):
            for text, color in ((line[cursor:match.start()], _COLORS["ink"]), (match.group(), _COLORS["brand"])):
                draw.text((x, y), text, font=font, fill=color)
                x += draw.textlength(text, font=font)
            cursor = match.end()
        draw.text((x, y), line[cursor:], font=font, fill=_COLORS["ink"])
        y += pitch
    framed = Image.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(3)), image)
    framed.save(path, "PNG", compress_level=1)


def _write_captions(scenes: Sequence[Sequence[Phrase]], path: Path, *, font_path: Path) -> None:
    """자막 파일. 줄바꿈은 여기서 어절 경계에 넣는다(`CAPTION_WIDTH` 참고)."""
    def stamp(seconds: float) -> str:
        ms = round(seconds * 1000)
        return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"

    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    font = _font(font_path, CAPTION_FONT_SIZE)
    blocks = [
        f"{index}\n{stamp(phrase.start)} --> {stamp(phrase.end)}\n"
        + "\n".join(_caption_lines(draw, phrase.text, font)) + "\n"
        for index, phrase in enumerate((p for scene in scenes for p in scene), start=1)
    ]
    path.write_text("\n".join(blocks), encoding="utf-8", newline="\n")


Beat = tuple[str, float, Scene, "int | None"]


def _ease(share: float) -> float:
    """처음에 빠르고 끝에서 느려지는 진행률(cubic ease-out)."""
    return 1 - (1 - share) ** 3


def _countup(scene: Scene, seconds: float, *, shown: int) -> list[Beat]:
    """새로 뜬 선택지의 확률이 0에서 제자리까지 차오르는 정지 프레임들.

    올라가는 동안에는 정수만 보여 준다 — 소수점 둘째 자리까지 흔들리면 읽히지
    않고 어지럽기만 하다. 확정된 값은 마지막 프레임에 한 번 제대로 선다.
    숫자로 읽히지 않는 수치나 짧은 구간은 그대로 한 장이다.
    """
    beat = f"option-{shown}"
    label, percent, probability = scene.options[shown - 1]
    match = _METRIC_NUMBER.fullmatch(percent.strip())
    if not match or seconds < COUNTUP_MIN_BEAT:
        return [(beat, seconds, scene, shown)]
    target, unit = float(match[1]), match[2]
    step = COUNTUP_SECONDS / COUNTUP_STEPS
    rising = [
        (beat, step, replace(scene, options=(
            scene.options[:shown - 1]
            + ((label, f"{target * _ease(n / COUNTUP_STEPS):.0f}{unit}", probability * _ease(n / COUNTUP_STEPS)),)
            + scene.options[shown:]
        )), shown)
        for n in range(COUNTUP_STEPS)
    ]
    return rising + [(beat, seconds - COUNTUP_SECONDS, scene, shown)]


def _beats(scene: Scene, seconds: float) -> list[Beat]:
    """한 장면을 화면이 바뀌는 순간들로 나눈다.

    선택지가 있는 장면은 질문만 선 화면으로 열고, 선택지가 말의 순서대로 하나씩
    쌓인다. 도입·마무리는 제목만 먼저 세운 뒤 문구를 얹는다 — 한 장을 20초씩
    그대로 두면 화면이 멈춘 것처럼 보인다.
    """
    if scene.options:
        # 확률을 말하기 시작하는 자리에서 선택지를 띄운다. 이유·질문이 먼저 나오므로
        # 고정 3.2초를 쓰면 말보다 화면이 앞서 간다. 비율이 없으면 예전 값.
        opening = (min(max(seconds * scene.options_at, 1.0), seconds * .8)
                   if scene.options_at else min(3.2, seconds * .35))
        beats: list[Beat] = [("question", opening, scene, 0)]
        share = (seconds - opening) / len(scene.options)
        for shown in range(1, len(scene.options) + 1):
            beats.extend(_countup(scene, share, shown=shown))
        return beats
    if seconds < 2 * COUNTUP_MIN_BEAT:
        return [("card", seconds, scene, None)]
    opening = min(2.2, seconds * .3)
    return [("open", opening, replace(scene, body=""), None), ("card", seconds - opening, scene, None)]


def _watch_beats(scene: Scene, seconds: float, *, cut: bool = False) -> list[tuple]:
    """추적 장면의 박자. 열리자마자 추이선이 왼쪽에서부터 그려지고, 확률을 말하기 시작할 때 오늘 숫자가 뜬다.

    `cut`이면 그 앞에 여는 컷이 먼저 선다. 컷은 여는 말의 절반을 넘지 않는다 — 숫자만 짧게 잇는 날에도 숫자가
    뜨기 전에 추이선이 그려질 시간이 남는다. 남은 시간이 모자라면 선을 그만큼 빨리 그리고, 그것도 안 되면 다 그린
    선으로 연다.
    """
    opening = (min(max(seconds * scene.options_at, 1.0), seconds * .8)
               if scene.options_at else min(3.2, seconds * .35))
    rest = seconds - opening
    lead = min(CUT_SECONDS, opening * .5) if cut else 0.0
    beats = [("cut", lead, scene, 0, 0.0)] if cut else []
    left = opening - lead
    # 선을 다 그린 뒤 숫자가 뜨기까지 잠깐은 선이 서 있어야 한다.
    drawn = min(TREND_SECONDS, left - .3)
    if drawn < .6:
        return [*beats, ("question", left, scene, 0, 1.0), ("trend", rest, scene, 1, 1.0)]
    steps = round(TREND_STEPS * drawn / TREND_SECONDS)
    drawing = [("question", drawn / steps, scene, 0, (n + 1) / (steps + 1)) for n in range(steps)]
    return [*beats, *drawing, ("question", left - drawn, scene, 0, 1.0), ("trend", rest, scene, 1, 1.0)]


def render_video(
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
    # 목표 길이는 편집 참고값이다. 음성 전체와 마지막 여운을 먼저 보존한다.
    duration = probe_duration(audio_path, ffprobe_bin=ffprobe_bin) + 0.6
    scene_phrases = _phrases([scene.narration for scene in scenario.scenes], scene_words, duration)
    scene_durations = _scene_durations(scene_phrases, duration)
    captions = work_dir / "phrases.srt"
    _write_captions(scene_phrases, captions, font_path=font_path)
    images, timeline = [], []
    cursor, merging = 0.0, None
    body = [scene for scene in scenario.scenes if scene.kind == "consensus"]
    body_start = next((n for n, scene in enumerate(scenario.scenes) if scene.kind == "consensus"), None)
    for index, (scene, seconds) in enumerate(zip(scenario.scenes, scene_durations), start=1):
        listed = scene.kind == "consensus"
        if scene.kind == "watch" and scene.trend and scene.options:
            beats = _watch_beats(scene, seconds, cut=_picture(scene.cut, (WIDTH, HEIGHT)) is not None)
        elif listed:
            beats = _beats(scene, seconds)
            active = index - 1 - body_start
            # 질문이 바뀌면 먼저 새 줄이 펼쳐지고 앞 줄이 접힌다(첫 박자의 앞부분).
            name, hold, display, shown = beats[0]
            drop = min(DROP_SECONDS, hold * .5)
            step = drop / DROP_STEPS
            opening = [(f"drop-{n}", step, display, shown, (n + 1) / DROP_STEPS) for n in range(DROP_STEPS)]
            beats = opening + [(name, hold - drop, display, shown, 1.0)] + [(*beat, 1.0) for beat in beats[1:]]
        else:
            beats = [(*beat, 1.0) for beat in _beats(scene, seconds)]
        for position, (beat, hold, display_scene, shown, progress) in enumerate(beats, start=1):
            frame = work_dir / f"frame-{index:02d}-{position:03d}-{beat}.png"
            if beat == "cut":
                render_cut_frame(display_scene, frame, font_path=font_path, index=index, total=len(scenario.scenes))
            elif listed:
                rows = list(body)
                rows[active] = display_scene
                render_list_frame(rows, frame, font_path=font_path, active=active,
                                  previous=active - 1 if active > 0 else None, progress=progress, shown=shown,
                                  leading=body_start, trailing=len(scenario.scenes) - body_start - len(body),
                                  ticker=scenario.ticker)
            else:
                render_frame(display_scene, frame, font_path=font_path, index=index, total=len(scenario.scenes),
                             shown=shown, reveal=progress, ticker=scenario.ticker)
            images.append({"path": str(frame.resolve()), "start": cursor, "duration": hold})
            # 카운트업·펼침은 한 프레임씩 기록하지 않는다 — 검수자가 보는 것은 수치가 머무는 구간이다.
            # 앞 장면과 제목이 같을 수 있으므로 장면 번호로 구분한다.
            kind = "drop" if beat.startswith("drop-") else beat
            if merging == (index, kind):
                timeline[-1]["duration"] = round(timeline[-1]["duration"] + hold, 3)
            else:
                timeline.append({"start": round(cursor, 3), "duration": round(hold, 3),
                                 "scene": scene.title, "beat": kind})
            merging = (index, kind)
            cursor += hold
    from .blender_render import compose

    draw = ImageDraw.Draw(Image.new("L", (1, 1)))
    font = _font(font_path, CAPTION_FONT_SIZE)
    subtitles = []
    # 도입·마무리는 자막을 띄우지 않는다(운영자 결정 2026-10-10) — 고정 머리말이 같은 말을 이미 크게 보인다.
    spoken = (phrase for scene, group in zip(scenario.scenes, scene_phrases, strict=True)
              if scene.kind not in UNCAPTIONED for phrase in group)
    for number, phrase in enumerate(spoken, start=1):
        caption = work_dir / f"caption-{number:03d}.png"
        _caption_frame(_caption_lines(draw, phrase.text, font), caption, font_path=font_path)
        subtitles.append({"start": phrase.start, "end": phrase.end, "path": str(caption.resolve())})
    compose(images=images, subtitles=subtitles, audio_path=audio_path,
            output_path=output_path, work_dir=work_dir, duration=duration, blender_bin=blender_bin,
            narration_gain=narration_gain)
    output_path.with_suffix(".timeline.json").write_text(
        json.dumps(timeline, ensure_ascii=False, indent=2), encoding="utf-8", newline="\n"
    )
    return duration
