from __future__ import annotations

from array import array
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Sequence
import asyncio
import json
import re
import logging
import subprocess
import tempfile

import edge_tts
from edge_tts.exceptions import EdgeTTSException

from . import edge_token
from . import elevenlabs_tts
from .config import Settings

# 서버가 v1 토큰을 거절한다(2026-10-10~). 상류가 고친 판을 내면 지운다 — edge_token.py 머리말.
edge_token.install()


logger = logging.getLogger(__name__)


# 호흡. edge-tts는 문장 사이도 장면 사이도 똑같이 0.86초로 읽어서, 화면이 새
# 분야로 넘어가는데 목소리는 쉬지 않았다. 새 장면의 첫 마디가 잘린 것처럼
# 들리던 원인이다. 그래서 합성 뒤에 자리마다 다른 쉼을 넣는다 — 한 값으로
# 고정하면 어디서나 똑같이 끊겨 사람이 읽는 리듬이 아니게 된다.
#
# 도입에서 첫 이슈로는 흐름을 끊지 않을 만큼만 쉬고, 이슈와 이슈 사이는 주제가
# 통째로 바뀌므로 넓히며, 마지막 고지문 앞에서 가장 길게 쉰다. 프레임 하나가
# 24ms이므로 실제 값은 이 근처로 떨어진다. 자막·화면이 언제 넘어가는지는
# render.SCENE_LEAD가 정한다.
#
# 값은 짧게 둔다(2026-09-26 조정). 1.15~1.8초를 넣던 동안 79초 영상의 23%가 완전한
# 무음이었고, 배경음이 없어 쉼마다 "볼륨이 0으로 떨어졌다 돌아오는" 소리로 들렸다.
# 문장 사이의 원래 호흡(0.86초)도 쇼츠에는 길어 줄인다 — 늘리기만 하던 것을
# 늘리고 줄이는 쪽으로 바꿨다.
#
# 2026-10-07 운영자 요청으로 다시 조금 넓혔다 — 길이 여유(쇼츠 한도 3분)가 있는데 문장이 숨 쉴 틈 없이
# 붙어 대사가 문단을 이어 붙인 것처럼 들렸다. 09-26의 무음 문제를 피해 예전 값(1.15~1.8초)보다는 짧게 둔다.
OPENING_PAUSE_SECONDS = 0.9
TOPIC_PAUSE_SECONDS = 1.2
CLOSING_PAUSE_SECONDS = 1.3
# 장면 안 문장 끝의 쉼.
SENTENCE_PAUSE_SECONDS = 0.7
# 장면의 첫 문장(여는 말 "먼저 국제유가부터 보겠습니다.") 뒤의 쉼. 주제를 알린 뒤 바로 사실·숫자를 이어 붙이면
# 정보를 급하게 쏟아내는 느낌이 들었다(운영자 지적 2026-10-08). 장면 경계(1.2초)보다는 짧다.
OPENER_PAUSE_SECONDS = 1.0
_SENTENCE_END = (".", "!", "?")
# 쉼을 줄일 때 말소리 양 끝에 남겨 두는 여유. 단어 시각은 수십 ms 어긋날 수 있어
# 이 안쪽만 덜어 내야 말꼬리·첫소리가 잘리지 않는다.
_GUARD_SECONDS = 0.12
# 잘라 붙인 자리의 짧은 페이드. 이음매에서 파형이 튀지 않게 한다.
_FADE_SECONDS = 0.02
_SAMPLE_RATE = 24000
# 음성 속도 상한. ElevenLabs API는 1.2배까지이고, 그 위(운영자 지시 2026-11-21: 전체 10% 빠르게 → 1.232)는
# `_retime`이 맡는다. 편집 지시(tts_rate +50%)가 끝없이 빨라지지 않게 전체 상한을 둔다.
_ELEVENLABS_MAX_SPEED = 1.2
_MAX_SPEED = 1.35


class TTSError(RuntimeError):
    pass


@dataclass(frozen=True)
class Word:
    """TTS가 보고한 한 단어의 실제 발화 구간과 자막에서 찾을 글."""

    start: float
    end: float
    text: str


# ElevenLabs는 한 번에 받는 글자 수가 정해져 있고(숫자를 읽는 말로 풀면 원고보다 길어진다) 응답 제한 시간도 있다.
# 숏폼은 한 번에 합성하고, 긴 롱폼만 장면 경계에서 나눠 합성해 이어 붙인다.
ELEVEN_CHUNK_CHARS = 3500


def _chunks(narrations: Sequence[str]) -> list[list[str]]:
    chunks: list[list[str]] = []
    size = 0
    for text in narrations:
        if not chunks or size + len(text) > ELEVEN_CHUNK_CHARS:
            chunks.append([])
            size = 0
        chunks[-1].append(text)
        size += len(text)
    return chunks


def _eleven(narrations: Sequence[str], audio_path: Path, ffmpeg_bin: str, options: dict):
    """(음성, [(시작, 끝, 단어)]). 묶음이 여럿이면 앞 묶음 길이만큼 시각을 밀고 MP3를 이어 붙인다."""
    chunks = _chunks(narrations)
    if len(chunks) == 1:
        return elevenlabs_tts.generate(spoken_text("\n".join(narrations)), **options)
    words: list[tuple[float, float, str]] = []
    offset = 0.0
    with tempfile.TemporaryDirectory(prefix=".tts-chunks-", dir=audio_path.parent) as work:
        parts = []
        for number, chunk in enumerate(chunks):
            audio, aligned = elevenlabs_tts.generate(spoken_text("\n".join(chunk)), **options)
            part = Path(work) / f"{number:02d}.mp3"
            part.write_bytes(audio)
            parts.append(part)
            words.extend((start + offset, end + offset, text) for start, end, text in aligned)
            offset += _decoded_seconds(part, ffmpeg_bin)
        listing = Path(work) / "list.txt"
        listing.write_text("".join(f"file '{part.name}'\n" for part in parts), encoding="utf-8")
        joined = Path(work) / "joined.mp3"
        subprocess.run([ffmpeg_bin, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(listing),
                        "-c", "copy", str(joined)], check=True, capture_output=True)
        return joined.read_bytes(), words


def _decoded_seconds(path: Path, ffmpeg_bin: str) -> float:
    """디코딩한 길이. MP3 머리말의 추정 길이를 쓰면 묶음마다 자막이 조금씩 밀린다."""
    raw = subprocess.run([ffmpeg_bin, "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                         check=True, capture_output=True).stdout
    return len(raw) / 32000


def synthesize(
    narrations: Sequence[str],
    *,
    audio_path: Path,
    words_path: Path,
    voice: str,
    rate: str,
    ffmpeg_bin: str = "ffmpeg",
    settings: Settings | None = None,
    synthesis_info: dict | None = None,
) -> tuple[tuple[Word, ...], ...]:
    """장면 원고 전체를 한 번에 합성하고 장면별 단어 시각을 돌려준다.

    CLI(`python -m edge_tts`)로는 단어 시각을 받을 수 없다. CLI에는 boundary를
    고르는 옵션이 없어 SentenceBoundary만 쓰는데, 그 이벤트의 duration은 문장
    뒤 쉼(약 0.86초)까지 포함한다. 그래서 문장 큐의 끝이 마지막 단어보다 늘
    0.8초쯤 뒤에 찍혔고, 그 부풀려진 창을 글자 수로 나눠 자막을 쪼개니 분할점이
    통째로 밀려 뒷 문구가 말보다 0.4~1.0초 늦게 떴다. 단어 단위로 받으면 그
    추정 자체가 없어진다.

    합성은 한 번뿐이다 — 장면별로 따로 합성해 이어 붙이면 경계마다 음색과
    호흡이 다시 시작된다. 장면 사이 호흡만 뒤에서 넓힌다.
    """
    script = "\n".join(narrations)
    info = synthesis_info if synthesis_info is not None else {}
    info.clear()
    if settings is not None and settings.elevenlabs_api_key:
        try:
            # 기존 편집 속도는 기본 Jian 속도에 대한 상대 조정이다. SunHi는 종전 값을 쓴다.
            speed = max(0.7, min(_MAX_SPEED, settings.elevenlabs_speed * (1 + int(rate.rstrip("%")) / 100)))
            # ElevenLabs는 1.2배까지만 받는다. 넘는 몫은 받은 음성을 FFmpeg atempo로 마저 빠르게 한다(음높이 유지).
            api_speed = min(_ELEVENLABS_MAX_SPEED, speed)
            tempo = speed / api_speed
            audio, aligned = _eleven(narrations, audio_path, ffmpeg_bin, dict(
                api_key=settings.elevenlabs_api_key, voice=settings.elevenlabs_voice,
                model=settings.elevenlabs_model, speed=api_speed, stability=settings.elevenlabs_stability,
                similarity=settings.elevenlabs_similarity))
            if tempo > 1.001:
                aligned = [(start / tempo, end / tempo, text) for start, end, text in aligned]
            scenes = _split_by_scene(narrations, [Word(*word) for word in aligned])
            # 실패한 응답은 기존 음성에 덮어쓰지 않는다. 디코딩만 검사하고 원본 MP3를 보존한다.
            with tempfile.TemporaryDirectory(prefix=".tts-", dir=audio_path.parent) as work:
                candidate = Path(work) / "narration.mp3"
                candidate.write_bytes(audio)
                if tempo > 1.001:
                    candidate = _retime(candidate, tempo, ffmpeg_bin)
                samples = _decode(candidate, ffmpeg_bin)
                if not samples or len(samples) / _SAMPLE_RATE + 0.25 < aligned[-1][1]:
                    raise elevenlabs_tts.ElevenTTSError("truncated_audio")
                candidate.replace(audio_path)
            _write_words(words_path, scenes)
            info.update(provider="elevenlabs", voice=settings.elevenlabs_voice,
                        model=settings.elevenlabs_model, speed=speed,
                        stability=settings.elevenlabs_stability,
                        similarity=settings.elevenlabs_similarity)
            logger.info("음성 생성: ElevenLabs Jian, speed=%s stability=%s", speed, settings.elevenlabs_stability)
            return scenes  # ElevenLabs는 쉼 편집·속도 보정·재인코딩을 하지 않는다.
        except (elevenlabs_tts.ElevenTTSError, TTSError, OSError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, elevenlabs_tts.ElevenTTSError) else type(exc).__name__
            info["fallback_reason"] = reason
            logger.warning("ElevenLabs 생성 불가 (%s), Microsoft SunHi로 전환합니다", reason)
    elif settings is not None:
        info["fallback_reason"] = "missing_api_key"
        logger.info("ElevenLabs 키 없음, Microsoft SunHi로 생성합니다")
    try:
        asyncio.run(
            edge_tts.Communicate(
                spoken_text(script), voice, rate=rate, boundary="WordBoundary",
            ).save(str(audio_path), str(words_path))
        )
        words = _read_words(words_path)
    except (EdgeTTSException, OSError, ValueError, KeyError) as exc:
        raise TTSError(f"TTS 생성 실패: {exc}") from exc
    if not audio_path.is_file() or not words:
        raise TTSError("TTS가 음성이나 단어 시각을 돌려주지 않았습니다")

    scenes = _split_by_scene(narrations, words)
    scenes = _pace_breaths(audio_path, scenes, narrations, ffmpeg_bin=ffmpeg_bin)
    _write_words(words_path, scenes)
    info.update(provider="edge", voice=voice, rate=rate)
    return scenes


# 괄호 속 영문(티커·원어 표기)은 화면·자막에만 두고 읽지 않는다(운영자 결정 2026-10-08) —
# "한국 ETF(EWY)가"는 "한국 ETF가"로 읽는다. 원고(자막)는 그대로 두고 음성 합성에 보내는 글에서만 뺀다.
_UNSPOKEN = re.compile(r" ?\([A-Za-z0-9][A-Za-z0-9 .,&/+:'-]*\)")
# 한국 경제 매체·방송이 읽는 소리. 음성 엔진은 "S&P"를 "에스앤드피"로 읽는데 경제 분야의 관용은 "에스앤피"다
# (운영자 지적 2026-10-08). 화면·자막은 원래 표기를 둔다. 새 표기는 방송에서 실제로 그렇게 읽는 것만 더한다.
# 영문으로 남은 지수·거래소 이름도 매체가 읽는 대로 읽는다("NASDAQ"을 철자대로 읽으면 "나스다크"가 된다). 원고 프롬프트도
# 한국어 표기(나스닥·다우·코스피)를 쓰게 하므로 이것은 남은 영문에 대한 안전장치다.
SPOKEN_FORMS = {
    "S&P": "에스앤피", "M&A": "엠앤에이", "AT&T": "에이티앤티",
    "NASDAQ": "나스닥", "Nasdaq": "나스닥", "KOSPI": "코스피", "KOSDAQ": "코스닥", "Nikkei": "닛케이",
    "NIKKEI": "닛케이", "Dow Jones": "다우존스", "DAX": "닥스", "FTSE": "풋시", "Hang Seng": "항셍",
    "NYSE": "뉴욕증권거래소",
    # 화면·자막에는 주소를 그대로 적고 소리만 우리말로 읽는다(영문 철자로 읽으면 주소로 들리지 않는다).
    "nunchi.live": "눈치 닷 라이브",
    # 금리 폭 "25bp"는 음성이 철자를 뭉개 "옵"처럼 읽었다(운영자 지적 2026-11-11 영상). 금융 방송이 읽는 대로 "비피"다.
    "bp": "비피", "bps": "비피",
    # 영문 약어는 음성 엔진이 철자를 제멋대로 읽는다 — "ETF"를 "아이티에프"로 읽었다(운영자 지적 2026-11-13 영상:
    # "경제 금융 전문가가 이런 기초적 단어 발음을 틀리면 안 된다"). 경제 방송이 철자로 읽는 약어는 그 소리를 한글로
    # 못박는다. 목록은 11/7~11/13 대사에 나온 약어(AI·WTI·CEO·ETF·IPO·CPI·FOMC)와 같은 갈래의 지표·기관 이름이다.
    "ETF": "이티에프", "ETFs": "이티에프", "AI": "에이아이", "CEO": "씨이오", "IPO": "아이피오",
    "WTI": "더블유티아이", "FOMC": "에프오엠씨", "CPI": "씨피아이", "PCE": "피씨이", "PPI": "피피아이",
    "GDP": "지디피", "IMF": "아이엠에프", "ECB": "이씨비", "GPU": "지피유",
}
# 숫자 뒤의 단위가 읽는 법을 정한다. "질문 3개"를 "삼 개"로 읽으면 사람 말이 아니다(운영자 지적 2026-12-26) — 순우리말
# 숫자와 쓰는 단위만 한글로 풀어 보낸다. 나머지(년·월·일·회·퍼센트·3개월·3개국)는 한자음이 맞으므로 숫자를 그대로 둔다.
# "3번"은 횟수와 번호를 가릴 수 없어 두고, 시간·배는 관용(24시간, 주가수익비율 25배)이 한자음이라 작은 수만 바꾼다.
_ONES = ("", "한", "두", "세", "네", "다섯", "여섯", "일곱", "여덟", "아홉")
_TENS = ("", "열", "스물", "서른", "마흔", "쉰", "예순", "일흔", "여든", "아흔")
_COUNTED = (r"(?<![\d.,A-Za-z])(?:[1-9]\d?(?= ?(?:개(?![월국년소사])|명|곳|가지|건(?!강|설)|차례|살|마리))"
            r"|(?:1[0-2]|[1-9])(?= ?(?:시간|달(?!러)|시(?=[\s,.]|에|까지|부터|쯤|$)))|(?:10|[1-9])(?= ?배))")


def native_number(value: int) -> str:
    """단위 앞에 놓는 순우리말 숫자(1~99): 3 → 세, 20 → 스무, 21 → 스물한."""
    if not 1 <= value <= 99:
        raise ValueError(f"순우리말로 읽지 않는 수입니다: {value}")
    return "스무" if value == 20 else _TENS[value // 10] + _ONES[value % 10]


# 영문 낱말 중간("DAXX", "Nasdaqs")에서는 바꾸지 않는다.
_SPOKEN = re.compile(_UNSPOKEN.pattern + "|" + _COUNTED + "|" + "|".join(
    rf"(?<![A-Za-z]){re.escape(form)}(?![A-Za-z])" for form in sorted(SPOKEN_FORMS, key=len, reverse=True)))


def spoken_text(text: str) -> str:
    """음성 합성에 보낼 글. 괄호 속 영문을 빼고 관용 발음 표기를 바꿔 넣는다."""
    return _spoken_map(text)[0]


def _spoken_map(text: str) -> tuple[str, list[int]]:
    """읽는 글과, 그 글자마다 원고에서의 위치. 바꿔 읽는 말의 글자는 모두 원래 표기의 첫 글자를 가리킨다."""
    out: list[str] = []
    keep: list[int] = []
    last = 0
    for match in _SPOKEN.finditer(text):
        out.extend(text[last:match.start()])
        keep.extend(range(last, match.start()))
        # 띄어쓰기는 원고대로 둔다("2개를" → "두개를"). 두 단어로 갈라지면 자막이 "2"와 "개를" 사이에서 끊길 수 있다.
        form = match.group()
        replacement = native_number(int(form)) if form.isdigit() else SPOKEN_FORMS.get(form, "")
        out.extend(replacement)
        keep.extend([match.start()] * len(replacement))
        last = match.end()
    out.extend(text[last:])
    keep.extend(range(last, len(text)))
    return "".join(out), keep


def locate(text: str, words: Sequence[Word]) -> list[int]:
    """원고에서 각 단어가 시작하는 글자 위치.

    앞에서부터 순서대로 훑으므로 같은 말이 여러 번 나와도 어긋나지 않는다. 음성은 괄호 속 영문을 뺀 글을
    읽었으므로("ETF가") 그 글에서 찾고 원고 위치로 되돌린다 — 자막은 원고를 잘라 쓰므로 "(EWY)"가 남는다.
    """
    spoken, mapping = _spoken_map(text)
    positions, cursor = [], 0
    for word in words:
        position = spoken.find(word.text, cursor)
        if position < 0:
            raise TTSError(f"합성된 단어를 원고에서 찾지 못했습니다: {word.text}")
        positions.append(mapping[position])
        cursor = position + len(word.text)
    return positions


def _read_words(path: Path) -> tuple[Word, ...]:
    """단어 시각 파일을 읽는다. offset·duration의 단위는 100나노초다."""
    words: list[Word] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        offset, duration = event["offset"], event["duration"]
        words.append(Word(offset / 1e7, (offset + duration) / 1e7, event["text"]))
    return tuple(words)


def _write_words(path: Path, scenes: Sequence[Sequence[Word]]) -> None:
    """호흡을 넣은 뒤의 시각으로 파일을 다시 쓴다 — 옆에 놓인 음성과 맞아야 한다."""
    lines = [
        json.dumps({"type": "WordBoundary", "offset": round(word.start * 1e7),
                    "duration": round((word.end - word.start) * 1e7), "text": word.text},
                   ensure_ascii=False)
        for scene in scenes for word in scene
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _split_by_scene(
    narrations: Sequence[str], words: Sequence[Word],
) -> tuple[tuple[Word, ...], ...]:
    """이어 읽은 단어들을 원고 위치로 장면에 나눠 담는다."""
    script = "\n".join(narrations)
    positions = locate(script, words)
    scenes: list[tuple[Word, ...]] = []
    start = 0
    for narration in narrations:
        end = start + len(narration)
        members = tuple(word for word, at in zip(words, positions) if start <= at < end)
        if not members:
            raise TTSError(f"장면 원고를 읽은 음성이 없습니다: {narration[:30]}")
        scenes.append(members)
        start = end + 1
    return tuple(scenes)


def scene_pauses(count: int) -> tuple[float, ...]:
    """장면 경계마다의 목표 쉼. 자리에 따라 다르다(위 상수의 설명)."""
    if count < 2:
        return ()
    gaps = [TOPIC_PAUSE_SECONDS] * (count - 1)
    gaps[0] = OPENING_PAUSE_SECONDS
    gaps[-1] = CLOSING_PAUSE_SECONDS
    return tuple(gaps)


def _sentence_breaths(narration: str, words: Sequence[Word]) -> dict[int, float]:
    """장면 안에서 문장이 끝나는 단어 번호와 그 자리의 목표 쉼.

    문장이 끝났는지는 두 단어 사이에 남은 원고 글자로 본다 — edge-tts는 문장
    부호를 단어로 돌려주지 않는다.
    """
    starts = locate(narration, words)
    breaths: dict[int, float] = {}
    for index, (word, start) in enumerate(zip(words[:-1], starts)):
        between = narration[start + len(word.text):starts[index + 1]]
        if any(mark in between for mark in _SENTENCE_END):
            # 첫 문장 끝은 여는 말이 끝나는 자리다 — 조금 더 쉰다.
            breaths[index] = SENTENCE_PAUSE_SECONDS if breaths else OPENER_PAUSE_SECONDS
    return breaths


def _decode(audio_path: Path, ffmpeg_bin: str) -> array:
    try:
        result = subprocess.run(
            [ffmpeg_bin, "-v", "error", "-i", str(audio_path), "-f", "s16le", "-ac", "1",
             "-ar", str(_SAMPLE_RATE), "-"],
            capture_output=True, check=False,
        )
    except OSError as exc:
        raise TTSError(f"FFmpeg를 실행하지 못했습니다: {exc}") from exc
    if result.returncode or not result.stdout:
        raise TTSError(f"음성을 PCM으로 풀지 못했습니다: {result.stderr[-300:]!r}")
    samples = array("h")
    samples.frombytes(result.stdout[: len(result.stdout) // 2 * 2])
    return samples


def _retime(audio_path: Path, tempo: float, ffmpeg_bin: str) -> Path:
    """음높이를 그대로 두고 `tempo`배 빠르게 한 MP3를 같은 폴더에 만들어 돌려준다."""
    target = audio_path.with_name(f"tempo-{audio_path.name}")
    try:
        result = subprocess.run(
            [ffmpeg_bin, "-v", "error", "-y", "-i", str(audio_path), "-filter:a", f"atempo={tempo:.4f}",
             "-c:a", "libmp3lame", "-b:a", "96k", str(target)],
            capture_output=True, check=False,
        )
    except OSError as exc:
        raise TTSError(f"FFmpeg를 실행하지 못했습니다: {exc}") from exc
    if result.returncode:
        raise TTSError(f"음성 속도를 조정하지 못했습니다: {result.stderr[-300:]!r}")
    return target


def _encode(samples: array, audio_path: Path, ffmpeg_bin: str) -> None:
    # 다시 MP3로 둔다 — 제작·수정·HyperFrames 내보내기가 모두 narration.mp3를 읽는다.
    # 원본(48kbps)보다 높은 비트레이트라 재압축 손실이 들리지 않는다.
    try:
        result = subprocess.run(
            [ffmpeg_bin, "-v", "error", "-y", "-f", "s16le", "-ar", str(_SAMPLE_RATE), "-ac", "1",
             "-i", "-", "-c:a", "libmp3lame", "-b:a", "96k", str(audio_path)],
            input=samples.tobytes(), capture_output=True, check=False,
        )
    except OSError as exc:
        raise TTSError(f"FFmpeg를 실행하지 못했습니다: {exc}") from exc
    if result.returncode:
        raise TTSError(f"쉼을 조정한 음성을 저장하지 못했습니다: {result.stderr[-300:]!r}")


def _fade(samples: array, start: int, length: int, *, rising: bool) -> None:
    """samples[start:start+length]에 선형 페이드를 제자리에서 건다."""
    end = min(len(samples), start + length)
    span = max(1, end - start)
    for offset, index in enumerate(range(max(0, start), end)):
        gain = (offset + 1) / span if rising else 1 - (offset + 1) / span
        samples[index] = int(samples[index] * gain)


def _pace_breaths(
    audio_path: Path, scenes: tuple[tuple[Word, ...], ...], narrations: Sequence[str],
    *, ffmpeg_bin: str = "ffmpeg",
) -> tuple[tuple[Word, ...], ...]:
    """문장·장면 경계의 쉼을 목표치로 늘리거나 줄인다.

    원고를 무엇으로 이어 붙여도(줄바꿈·빈 줄·말줄임표) 이 서비스가 주는 간격은
    0.863초로 고정이라, 쉼은 합성 뒤에 조정할 수밖에 없다.

    PCM에서 한다. 예전에는 MP3 무음 프레임을 복제해 넣었는데, 그 방식은 늘릴 수만
    있고 이음매에 페이드를 걸 수 없었다. 쉼 한가운데에서만 잘라 붙이고 말소리 쪽은
    `_GUARD_SECONDS` 안쪽을 건드리지 않는다. 이음매마다 짧은 페이드를 건다.
    """
    flat = [word for scene in scenes for word in scene]
    targets: dict[int, float] = {}
    boundaries: list[int] = []
    offset = 0
    for narration, scene in zip(narrations, scenes, strict=True):
        targets.update({offset + index: gap
                        for index, gap in _sentence_breaths(narration, scene).items()})
        offset += len(scene)
        boundaries.append(offset - 1)
    # 장면 경계는 문장 경계이기도 하다. 그 자리는 장면의 목표 쉼이 이긴다.
    targets.update(zip(boundaries, scene_pauses(len(scenes))))
    targets.pop(len(flat) - 1, None)
    if not targets:
        return scenes
    source = _decode(audio_path, ffmpeg_bin)
    fade = round(_FADE_SECONDS * _SAMPLE_RATE)
    paced, cursor, shift = array("h"), 0, 0.0
    marks: dict[int, float] = {}
    for index in sorted(targets):
        before, after = flat[index], flat[index + 1]
        gap = after.start - before.end
        delta = targets[index] - gap
        middle = max(cursor, round((before.end + after.start) / 2 * _SAMPLE_RATE))
        if delta > 0:
            paced.extend(source[cursor:middle])
            _fade(paced, len(paced) - fade, fade, rising=False)
            paced.extend(array("h", bytes(2 * round(delta * _SAMPLE_RATE))))
            cursor = middle
            head = len(paced)
            paced.extend(source[cursor:cursor + fade])
            _fade(paced, head, fade, rising=True)
            cursor += fade
            changed = delta
        else:
            removable = max(0.0, gap - 2 * _GUARD_SECONDS)
            cut = round(min(-delta, removable) * _SAMPLE_RATE)
            if cut <= 0:
                marks[index + 1] = shift
                continue
            left = max(cursor, middle - cut // 2)
            paced.extend(source[cursor:left])
            _fade(paced, len(paced) - fade, fade, rising=False)
            cursor = left + cut
            head = len(paced)
            paced.extend(source[cursor:cursor + fade])
            _fade(paced, head, fade, rising=True)
            cursor += fade
            changed = -cut / _SAMPLE_RATE
        shift += changed
        marks[index + 1] = shift
    paced.extend(source[cursor:])
    _encode(paced, audio_path, ffmpeg_bin)
    shifts, current = [], 0.0
    for position in range(len(flat)):
        current = marks.get(position, current)
        shifts.append(current)
    moved = iter(replace(word, start=word.start + by, end=word.end + by)
                 for word, by in zip(flat, shifts))
    return tuple(tuple(next(moved) for _ in scene) for scene in scenes)


