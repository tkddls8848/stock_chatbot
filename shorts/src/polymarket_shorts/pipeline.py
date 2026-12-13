from __future__ import annotations

from dataclasses import dataclass, fields, replace
from datetime import date, datetime, timedelta
import json
import logging
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
from time import sleep
from typing import Any
from zoneinfo import ZoneInfo

from .analysis import build_analysis, daily_ticker, record_yields
from .client import GenerationChanged, PolymarketWebClient, PriceHistory, SourceError
from .config import Settings
from .core.storage import read_json
from .corner import add_meanings, build as build_corner
from .highlights import HighlightError, select_issues, write_deep, write_issues
from .llm import LLMError
from .markets import _topic, shortlist, prepare_issue
from .media import attach_pictures
from .render import find_font, probe_duration, render_video
from .render_long import render_long_video
from .review import operation_lock, write_json, write_review
from .scenario import Scenario, Scene, build_long_scenario, build_scenario, teaser_view
from .speech import week_of_month
from .timely import related_news
from .tts import synthesize
from .watch import ledger_dir, refresh_watch
from .weekly import interest_trend, official_schedule


logger = logging.getLogger(__name__)


def produce_editorial(plan_path: Path, settings: Settings) -> ProductionResult:
    """확정된 제작 원고만 렌더한다. 원자료 재조회·재요약을 하지 않는다."""
    with operation_lock(plan_path.parent, ".workflow.lock"):
        return _produce_editorial(plan_path, settings)


def _produce_editorial(plan_path: Path, settings: Settings) -> ProductionResult:
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    rows = plan.get("scenes", [])
    sectors = {row.get("sector_key") for row in rows if row.get("kind") == "consensus"}
    if (plan.get("schema_version") != 1 or len(rows) != 7
            or sectors != {"macro", "geopolitics", "general", "composite", "equities"}
            or rows[0].get("kind") != "intro" or rows[-1].get("kind") != "outro"):
        raise ValueError("제작 원고는 도입·5개 분야·마무리를 포함해야 합니다")
    for row in rows:
        if not str(row.get("narration", "")).strip() or not row.get("evidence"):
            raise ValueError("모든 장면에 내레이션과 입력 근거가 필요합니다")
    if not (str(plan.get("title", "")).strip()
            and str(plan.get("description", "")).strip() and plan.get("tags")):
        raise ValueError("제작 원고에 게시 제목·설명·태그가 필요합니다")
    names = {field.name for field in fields(Scene)}
    scenario = Scenario(
        date=plan["date"], generation_id=plan["generation_id"],
        source_written_at=plan["source_written_at"],
        scenes=tuple(Scene(**{k: v for k, v in row.items() if k in names}) for row in rows),
    )
    result = produce_revision(scenario, editorial_metadata(plan, scenario), plan_path.parent, settings)
    production = read_json(plan_path.parent / "production.json")
    production["source_plan"] = str(plan_path)
    write_json(plan_path.parent / "production.json", production)
    return result


def long_dir(settings: Settings) -> Path:
    """롱폼(주 1회) 산출물의 자리. 안의 날짜 폴더는 숏폼과 같은 검수·승인·업로드 구조다."""
    return settings.output_dir / "long"


def latest_long_url(settings: Settings) -> str:
    """가장 최근에 게시한 롱폼의 주소. 숏폼 설명이 건다. 없으면 빈 글."""
    base = long_dir(settings)
    for folder in sorted(base.iterdir(), reverse=True) if base.is_dir() else []:
        for path in sorted(folder.rglob("upload.json")):
            for entry in (read_json(path).get("revisions") or {}).values():
                if isinstance(entry, dict) and entry.get("video_id"):
                    return f"https://www.youtube.com/watch?v={entry['video_id']}"
    return ""


def recently_featured(settings: Settings, today: date) -> tuple[set[str], set[str]]:
    """최근 `repeat_days`일(오늘 제외)에 영상으로 다룬 이벤트 ID와 주제.

    2026-09-23~27 영상 네 편이 모두 같은 연준·호르무즈 질문이었다 — 참여가 가장 몰린
    이슈를 매일 다시 골랐기 때문이다. 날짜별 폴더의 원자료(`source.json`, 없으면
    `scenario.json`)를 읽으므로 이 규칙 이전에 만든 영상도 센다. 주제는 날짜·숫자를
    뺀 제목 낱말(`_topic`)이라 "9월 30일까지"와 "12월 31일까지" 변형도 같은 주제다.
    """
    ids: set[str] = set()
    topics: set[str] = set()
    for back in range(1, settings.repeat_days + 1):
        day_dir = settings.output_dir / (today - timedelta(days=back)).isoformat()
        source = read_json(day_dir / "source.json")
        for issue in source.get("issues") or []:
            if isinstance(issue, dict) and issue.get("id"):
                ids.add(str(issue["id"]))
                topics.add(_topic(str(issue.get("title") or "")))
        for scene in read_json(day_dir / "scenario.json").get("scenes") or []:
            if isinstance(scene, dict) and scene.get("event_id"):
                ids.add(str(scene["event_id"]))
    topics.discard("")
    return ids, topics


# 서버 로컬 디스크에 제작일 폴더를 보관하는 기간(운영자 결정 2026-09-29). 영상은 YouTube에
# 올라가 있고, 날짜 폴더는 배경·클립·수정본까지 담아 매일 쌓이면 디스크를 채운다.
RETENTION_DAYS = 14


def prune_old_days(settings: Settings, today: date) -> list[Path]:
    """보관 기간이 지난 제작일 폴더를 통째로 지운다.

    오늘 포함 `RETENTION_DAYS`일만 남긴다. 반복 회피(`recently_featured`)가 지난
    `repeat_days`일 폴더를 읽으므로 그보다 짧게 지우지 않는다. 이름이 날짜가 아닌
    폴더(`state/` 등)는 건드리지 않는다. 지우지 못한 폴더는 경고만 남긴다 — 정리
    실패가 제작을 막지 않는다.
    """
    # 날짜 폴더를 지우기 전에 게시 당시 확률을 영속 상태로 옮긴다.
    # 보존 실패 때는 이번 삭제만 건너뛰고 제작은 계속한다.
    try:
        from .accuracy import collect
        collect(settings)
    except Exception:
        logger.warning("컨센서스 기록 보존 실패: 날짜 폴더 정리를 건너뜁니다")
        return []
    cutoff = today - timedelta(days=max(RETENTION_DAYS, settings.repeat_days + 1) - 1)
    removed = []
    folders = [folder for base in (settings.output_dir, long_dir(settings)) if base.is_dir()
               for folder in sorted(base.iterdir())]
    for folder in folders:
        try:
            day = date.fromisoformat(folder.name)
        except ValueError:
            continue
        if not folder.is_dir() or day >= cutoff:
            continue
        try:
            shutil.rmtree(folder)
        except OSError as exc:
            logger.warning("보관 기간이 지난 쇼츠 폴더를 지우지 못했습니다: %s (%s)", folder, exc)
            continue
        removed.append(folder)
    if removed:
        logger.info("보관 기간(%d일)이 지난 쇼츠 폴더 %d개를 지웠습니다", RETENTION_DAYS, len(removed))
    return removed


# 20시 순회 승격과 제작이 겹쳐 하루 두 번뿐인 예약 시도를 소진했다(2026-11-18).
# 같은 시도 안에서 60초 간격으로 두 번만 새 수집분을 읽는다. 웹 장애는 재시도하지 않는다.
GENERATION_RETRIES = 2
GENERATION_RETRY_SECONDS = 60


def prepare_daily(settings: Settings, today: date, day_dir: Path) -> Scenario | None:
    """선정·상세·원고 채우기를 같은 수집분으로 마치고, 세대 변경만 처음부터 재시도한다."""
    retries: list[dict] = []
    calls = 0
    for attempt in range(GENERATION_RETRIES + 1):
        audit: dict = {"llm_calls": calls, "generation_retries": list(retries)}
        try:
            return _prepare_daily(settings, today, day_dir, audit)
        except GenerationChanged as exc:
            audit.update({"status": "failed", "error": str(exc)})
            if attempt == GENERATION_RETRIES:
                raise
            retries.append({"generation_id": audit.get("generation_id"), "error": str(exc),
                            "llm_calls": audit["llm_calls"] - calls,
                            "requests": audit.get("requests", {})})
            calls = audit["llm_calls"]
            audit.update({"status": "generation_retry", "generation_retries": list(retries)})
            write_json(day_dir / "selection.json", audit)
            logger.warning("수집분 변경, %d초 뒤 스냅숏부터 재시도(%d/%d): %s",
                           GENERATION_RETRY_SECONDS, attempt + 1, GENERATION_RETRIES, exc)
            sleep(GENERATION_RETRY_SECONDS)
        except Exception as exc:
            audit.update({"status": "failed", "error": str(exc)})
            raise
        finally:
            write_json(day_dir / "selection.json", audit)


def _prepare_daily(settings: Settings, today: date, day_dir: Path, audit: dict) -> Scenario | None:
    """제작 판단의 원자료는 렌더 전에 보존한다."""
    client = PolymarketWebClient(settings.web_url)
    snapshot = client.snapshot()
    candidates, screening = shortlist(snapshot)
    audit.update(screening)
    # 오래 지켜볼 판의 기록은 영상이 나오지 않는 날에도 쌓여야 흐름이 끊기지 않는다. 그래서 선정 전에 쓰고,
    # 실패해도 제작을 멈추지 않되 감사 기록에 남긴다.
    audit["watch"] = refresh_watch(settings, today, snapshot, client, PriceHistory())
    tracked = _corner(settings, today, audit)
    used_ids, used_topics = recently_featured(settings, today)
    # 추적 코너가 매일 다루는 판과 같은 흐름의 판은 새 이슈로 다시 고르지 않는다. 코너 자신은 반복 회피의 대상이
    # 아니다. 2026-11-10 시험에서 "연준 1월 결정"을 추적하는 날 새 이슈 둘 중 하나가 "연준 추가 금리 인상"이었다.
    used_ids |= {view["event_id"] for view in tracked}
    used_topics |= {view["topic_key"] for view in tracked}
    if tracked:
        used_topics |= set(audit["watch"]["corner"]["same_theme"])
    fresh = [row for row in candidates
             if str(row["id"]) not in used_ids and row.get("topic_key") not in used_topics]
    audit["recently_featured"] = [
        {"id": row["id"], "title": row.get("title"), "reason": "최근 영상 또는 추적 코너에서 다룬 이슈"}
        for row in candidates if row not in fresh
    ]
    candidates = fresh
    audit.update({"generation_id": snapshot.generation_id, "generated_at": snapshot.summary["generated_at"],
                  "candidates": candidates, "selected": [], "rejected": []})
    day_dir.mkdir(parents=True, exist_ok=True)
    # 실패한 단계와 이미 지출한 조회도 다시 확인할 수 있도록 단계마다 원자적으로 저장한다.
    def save():
        audit["requests"] = dict(client.requests)
        write_json(day_dir / "selection.json", audit)
    save()
    gathered: list[dict] = []
    pool: list[dict] = []
    reference = datetime.fromisoformat(snapshot.summary["generated_at"])

    def gather(selected: list[dict]) -> list[dict]:
        """선정 이슈의 개별 질문·관련 기사를 읽는다. 잘못된 개별 가격은 그 이슈만 뺀다."""
        issues = []
        for candidate in selected:
            detail = client.detail(candidate["id"], snapshot.generation_id)
            try:
                issue = prepare_issue(candidate, detail, [])
            except SourceError as exc:
                audit["rejected"].append({"id": candidate["id"], "reason": str(exc)})
                continue
            issue["news"] = client.news(candidate["title"], reference=snapshot.summary["generated_at"])
            issue["market_news"] = related_news(issue, pool, reference)
            issues.append(issue)
        gathered.extend(issues)
        audit["market_news"] = {"pool": len(pool),
                                "matched": {issue["id"]: len(issue["market_news"]) for issue in gathered}}
        # 세대가 바뀌었으면 원고를 쓰기 전에 멈춘다.
        client.confirm(snapshot.generation_id)
        write_json(day_dir / "source.json", {"summary": snapshot.summary, "issues": gathered, "tracked": tracked})
        return issues

    def write(issues: list[dict], total: int) -> tuple[list[dict], list[dict]]:
        """원고를 쓰고 검증을 통과한 이슈와 원고만 돌려준다. 분량은 영상 전체 이슈 수(`total`)로 나눈다."""
        audit["llm_calls"] += 1
        save()
        failures: dict[str, list[str]] = {}
        scripts = write_issues(issues, settings, failures=failures, total=total)
        written = {script["id"] for script in scripts}
        for issue in issues:
            if issue["id"] not in written:
                audit["rejected"].append({"id": issue["id"], "reason": "원고 검증 실패(교정 후)",
                                          "errors": failures.get(str(issue["id"]), [])})
        return [issue for issue in issues if issue["id"] in written], scripts

    try:
        if candidates:
            audit["llm_calls"] += 1
            save()
        maximum = settings.new_issues
        selected = select_issues(candidates, settings, rejected=audit["rejected"], maximum=maximum)
        audit["selected"] = selected
        save()
        # 우리가 모은 시장 뉴스는 선정이 끝난 뒤 한 번만 읽는다 — 고를 이슈가 없으면 읽을 이유가 없다.
        pool = client.market_news() if selected else []
        issues = gather(selected)
        if not issues:
            tried = {str(row["id"]) for row in (*audit["selected"], *audit["rejected"])}
            reserve = [row for row in candidates if str(row["id"]) not in tried]
            record = audit["reselect"] = {"reserve": len(reserve), "selected": [], "produced": 0}
            if reserve:
                audit["llm_calls"] += 1
                save()
                extra = select_issues(reserve, settings, rejected=audit["rejected"], maximum=maximum)
                record["selected"] = [row["id"] for row in extra]
                audit["selected"] = audit["selected"] + extra
                save()
                # 첫 선정이 전부 탈락했으면 gather가 쓸 시장 뉴스도 아직 읽지 않았다.
                if extra and not selected:
                    pool = client.market_news()
                issues = gather(extra)
                record["produced"] = len(issues)
        if not issues:
            audit["status"] = "no_suitable_issues"
            save()
            return None
        planned = len(issues)
        issues, scripts = write(issues, planned)
        # 원고 검증에서 빠졌거나 선정이 모자라면 남은 후보로 채운다.
        if len(issues) < settings.new_issues:
            issues, scripts = _backfill(issues, scripts, settings.new_issues - len(issues), candidates, settings,
                                        audit, save, gather, write)
        teaser = teaser_view(tracked)
        scenario = _fit(
            issues, scripts, audit, settings.max_script_chars,
            lambda kept, written: build_scenario(snapshot, kept, written, production_date=today, teaser=teaser))
        scenario, audit["pictures"] = attach_pictures(scenario, day_dir, settings)
        scenario = replace(scenario, ticker=daily_ticker(settings, today))
        try:
            record_yields(settings)
        except Exception:
            logger.warning("국채금리 저장 실패: 다음 제작에서 다시 시도합니다", exc_info=True)
        audit["ticker"] = [list(row) for row in scenario.ticker]
        audit.update({"status": "script_ready", "scripts": scripts, "produced_issues": len(issues)})
        save()
        write_json(day_dir / "scenario.json", scenario.to_dict())
        return scenario
    except Exception as exc:
        audit["status"] = "failed"
        audit["error"] = str(exc)
        raise
    finally:
        save()


def _fit(issues: list[dict], scripts: list[dict], audit: dict, limit: int, build) -> Scenario:
    """대사가 쇼츠 길이 한도를 넘으면 마지막 새 이슈부터 빼고 다시 짠다(`Settings.max_script_chars`).

    음성을 만들기 전에 글자 수로 막는다 — 길이를 업로드 때 재면 그날 영상이 통째로 못 올라간다. 원고를 줄여
    달라고 모델을 다시 부르지 않고, 이슈 하나는 한도를 넘어도 남긴다. 뺀 이슈는 `selection.json`에 남는다.
    """
    scenario = build(issues, scripts)
    while len(issues) > 1 and (chars := sum(len(scene.narration) for scene in scenario.scenes)) > limit:
        dropped = issues.pop()
        scripts.pop()
        logger.warning("대사 %d자가 쇼츠 길이 한도 %d자를 넘어 이슈 %s를 뺍니다", chars, limit, dropped["id"])
        audit["rejected"].append({"id": dropped["id"], "reason": f"대사 {chars}자가 쇼츠 길이 한도 {limit}자를 넘어 뺌"})
        scenario = build(issues, scripts)
    return scenario


def _corner(settings: Settings, today: date, audit: dict) -> list[dict]:
    """추적 코너의 재료. 어떤 실패도 제작을 멈추지 않는다 — 코너 없이 새 이슈만으로 만든다."""
    try:
        tracked, audit["watch"]["corner"] = build_corner(settings, today)
    except (HighlightError, LLMError, OSError, KeyError, TypeError, ValueError) as exc:
        logger.warning("추적 코너를 만들지 못했습니다: %s", exc)
        audit["watch"]["corner"] = {"error": str(exc)}
        return []
    return tracked


def _backfill(issues: list[dict], scripts: list[dict], missing: int, candidates: list[dict], settings: Settings,
              audit: dict, save, gather, write) -> tuple[list[dict], list[dict]]:
    """모자란 수만큼 남은 후보에서 다시 골라 원고를 쓴다(한 번만, 운영자 지시 2026-10-10).

    빠진 이슈를 채우지 않아 10/9·10/10 영상이 이슈 하나로 끝났다. 이미 고른·뺀 이슈와 남은 이슈의 분야·주제는
    후보에서 뺀다. 채우기가 실패해도 이미 통과한 이슈로 영상을 만든다.
    """
    tried = {str(row["id"]) for row in (*audit["selected"], *audit["rejected"])}
    sectors = {issue["sector"] for issue in issues}
    topics = {issue.get("topic_key") for issue in issues}
    reserve = [row for row in candidates if str(row["id"]) not in tried
               and row["sector"] not in sectors and row.get("topic_key") not in topics]
    record = audit["backfill"] = {"missing": missing, "reserve": len(reserve), "selected": [], "produced": 0}
    if not reserve:
        return issues, scripts
    try:
        audit["llm_calls"] += 1
        save()
        extra = select_issues(reserve, settings, rejected=audit["rejected"], maximum=missing)
        record["selected"] = [row["id"] for row in extra]
        audit["selected"] = audit["selected"] + extra
        save()
        added = gather(extra)
        if not added:
            return issues, scripts
        added, more = write(added, len(issues) + len(added))
    except GenerationChanged:
        raise
    except (HighlightError, LLMError, SourceError) as exc:
        record["error"] = str(exc)
        logger.warning("빈자리 채우기 실패, 통과한 이슈로 만든다: %s", exc)
        return issues, scripts
    record["produced"] = len(added)
    return issues + added, scripts + more


def produce_revision(
    scenario: Scenario, metadata: dict[str, Any], target: Path, settings: Settings,
) -> ProductionResult:
    """고정된 시나리오를 하나의 연속 음성으로 렌더하고 새 검수를 요구한다."""
    work = target / "media"
    work.mkdir(parents=True, exist_ok=True)
    # 편집 단위는 장면으로 유지하지만 최종 음성은 전체 원고를 한 번에 합성한다.
    # 장면별 TTS를 잘라 이어 붙이면 경계마다 음색과 호흡이 다시 시작된다.
    audio, spoken = work / "narration.mp3", work / "narration.words.jsonl"
    synthesis_info: dict = {}
    scene_words = synthesize(
        [scene.narration for scene in scenario.scenes], audio_path=audio, words_path=spoken,
        voice=settings.tts_voice, rate=settings.tts_rate, ffmpeg_bin=settings.ffmpeg_bin,
        settings=settings, synthesis_info=synthesis_info,
    )
    video = target / f"nunchi-editorial-{scenario.date}.mp4"
    render = render_long_video if scenario.layout == "long" else render_video
    duration = render(
        scenario, audio_path=audio, scene_words=scene_words, output_path=video,
        work_dir=work, font_path=find_font(),
        blender_bin=settings.blender_bin, ffprobe_bin=settings.ffprobe_bin,
        narration_gain=1.0 if synthesis_info.get("provider") == "elevenlabs" else 1.3,
    )
    script = write_review(
        target, scenario=scenario, metadata=metadata, video=video,
        duration=duration, timezone=settings.timezone,
    )
    if scenario.layout == "long":
        _write_preview(video, target / "preview.mp4", settings)
    write_json(target / "scenario.json", scenario.to_dict())
    write_json(target / "production.json", {
        "title": metadata["title"], "generation_id": scenario.generation_id,
        "duration_seconds": duration, "voice": settings.tts_voice, "rate": settings.tts_rate,
        "synthesis": "continuous", "tts": synthesis_info,
        "audio": str(audio), "words": str(spoken), "video": str(video),
    })
    return ProductionResult(
        status="pending_review", date=scenario.date,
        video_path=str(video), review_path=str(script),
    )


def _write_preview(video: Path, preview: Path, settings: Settings) -> None:
    """텔레그램에서 볼 저화질 사본. 롱폼 원본은 텔레그램 상한(50MB)을 넘고, 게시 전에 볼 수 있어야 한다.

    실패해도 제작을 멈추지 않는다 — 미리보기가 없으면 봇이 서버 경로를 알린다.
    """
    command = [settings.ffmpeg_bin, "-v", "error", "-y", "-i", str(video), "-vf", "scale=854:480",
               "-c:v", "libx264", "-preset", "veryfast", "-b:v", "170k", "-c:a", "aac", "-b:a", "48k",
               "-movflags", "+faststart", str(preview)]
    try:
        subprocess.run(command, check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        preview.unlink(missing_ok=True)
        logger.warning("미리보기 영상을 만들지 못했습니다: %s", exc)


@dataclass(frozen=True)
class ProductionResult:
    status: str
    date: str
    video_path: str | None = None
    review_path: str | None = None


def editorial_metadata(plan: dict[str, Any], scenario: Scenario) -> dict[str, Any]:
    """게시 문구의 원본은 제작 원고다. 검수 피드백은 원고를 고쳐 반영한다."""
    return {
        "title": video_title(scenario.date),
        "description": plan["description"],
        "tags": list(plan["tags"]),
    }


def video_title(date_text: str) -> str:
    """게시 제목은 "yyyy-mm-dd 시장 컨센서스"로 통일한다(운영자 결정 2026-09-27).

    그날 다룬 이슈는 설명에 적는다. 자연어 편집으로도 바꾸지 않는다.
    """
    return f"{date_text} 시장 컨센서스"


VIDEO_TITLE_PATTERN = re.compile(re.escape(video_title("DATE")).replace("DATE", r"\d{4}-\d{2}-\d{2}"))


def info_time(stamp: str) -> str:
    """설명란의 기준 시각. ISO 원문(마이크로초·오프셋) 대신 한국 시각을 분까지만 적는다
    (운영자 결정 2026-09-28: "정보 기준 시각: 2026-09-28 18:00")."""
    return datetime.fromisoformat(stamp).astimezone(ZoneInfo("Asia/Seoul")).strftime("%Y-%m-%d %H:%M")


# 설명란 맨 위에 두는 사이트 주소. 더보기를 펼치지 않아도 보이는 자리다(운영자 결정 2026-09-29).
SITE_URL = "https://nunchi.live"
# 사업 문의 줄. 영문 한 줄로 단다(운영자 결정 2026-09-29).
CONTACT_LINE = "Business inquiries: tkddls8848@gmail.com"


def long_video_title(scenario: Scenario) -> str:
    """"이번 주 가장 크게 움직인 확률: 연준 금리 2027년 7월까지 인하 53.5%→46% | 12월 1주 흐름".

    매주 같은 고정 질문으로 단다(운영자 승인 2026-12-13). 고정 질문이 없는 주는 예전 "11월 5주 흐름: 추적 주제 · …"다.
    숏폼 제목 형식과 달라 쇼츠 보존 정리에 걸리지 않는다.
    """
    topics = [scene.title for scene in scenario.scenes if scene.kind == "watch"]
    head = f"{week_of_month(date.fromisoformat(scenario.date))} 흐름"
    intro = scenario.scenes[0] if scenario.scenes and scenario.scenes[0].kind == "intro" else None
    if intro and intro.metric:
        tail = f" {intro.metric} | {head}"
        lead = "이번 주 가장 크게 움직인 확률: "
        return lead + intro.metric_label[:100 - len(lead) - len(tail)].rstrip() + tail
    return (f"{head}: {' · '.join(topics)}" if topics else head)[:100]


def long_metadata_for(scenario: Scenario) -> dict[str, Any]:
    watched = [scene.title for scene in scenario.scenes if scene.kind == "watch"]
    themes = [name for scene in scenario.scenes if scene.kind == "interest" for name, _, _ in scene.options]
    dates = [f"{when} {name}" for scene in scenario.scenes if scene.kind == "schedule"
             for name, when, _ in scene.options]
    sources = [line.removeprefix("일정 출처: ") for scene in scenario.scenes if scene.kind == "schedule"
               for line in scene.evidence if line.startswith("일정 출처: ")]
    return {
        "title": long_video_title(scenario),
        "description": (
            f"질문별 조건과 전체 컨센서스는 여기서 확인하세요 👉 {SITE_URL}\n{CONTACT_LINE}\n\n"
            + (f"이번 주 가장 크게 움직인 확률: {scenario.scenes[0].metric_label} {scenario.scenes[0].metric}"
               "(일주일 전→지금)\n" if scenario.scenes and scenario.scenes[0].metric else "")
            + "한 주의 시장 분석, 계속 지켜보는 질문의 일주일, 사람들의 관심 추이, 다음 주 주요 일정을 정리합니다.\n"
            "시장 해설은 뉴스 제목을 바탕으로 한 정리이며 특정 자산의 매매를 권하지 않습니다.\n\n"
            + (f"계속 지켜보는 질문: {', '.join(watched)}\n" if watched else "")
            + (f"관심이 모인 주제: {', '.join(themes)}\n" if themes else "")
            + ("다음 주 일정(현지 날짜)\n" + "\n".join(dates) + "\n" if dates else "")
            + (f"일정 출처: {', '.join(sources)}\n" if sources else "")
            + f"정보 기준 시각: {info_time(scenario.source_written_at)}\n"
            "확률은 해외 집단 예측 참여자들의 전망을 모은 값이며, 사실 확정이나 "
            "투자 조언이 아닙니다.\n\n#집단예측 #컨센서스 #경제전망"
        ),
        "tags": ["집단 예측", "컨센서스", "경제 전망", "경제", "지정학"],
    }


# 상한을 넘으면 이 순서로 뺀다. 미국·한국 시장과 핵심 흐름의 앞 두 토막(무슨 일·확률 변화)은 남긴다.
_LONG_DROP_ORDER = ("EU", "JP", "CN", "watch")


def _fit_long(analysis: dict, limit: int, build) -> tuple[Scenario, list[str]]:
    """롱폼 원고를 상한(`Settings.long_max_chars`, 음성 크레딧) 안에 맞춘다. 문장을 자르지 않고 토막째 뺀다."""
    kept = {**analysis, "markets": list(analysis.get("markets") or []),
            "theme": dict(analysis["theme"]) if analysis.get("theme") else None}
    scenario = build(kept)
    dropped: list[str] = []
    for key in _LONG_DROP_ORDER:
        if sum(len(scene.narration) for scene in scenario.scenes) <= limit:
            break
        if any(item["market"] == key for item in kept["markets"]):
            kept["markets"] = [item for item in kept["markets"] if item["market"] != key]
        elif kept["theme"] and kept["theme"].get(key):
            kept["theme"][key] = []
        else:
            continue
        dropped.append(key)
        scenario = build(kept)
    return scenario, dropped


def prepare_long(settings: Settings, today: date, target: Path) -> Scenario | None:
    """롱폼의 재료를 모아 시나리오로 만든다. 수집분이 바뀌면 처음부터 다시 한다."""
    for attempt in range(GENERATION_RETRIES + 1):
        try:
            return _prepare_long(settings, today, target)
        except GenerationChanged as exc:
            if attempt == GENERATION_RETRIES:
                raise
            logger.warning("수집분 변경, %d초 뒤 다시 시도: %s", GENERATION_RETRY_SECONDS, exc)
            sleep(GENERATION_RETRY_SECONDS)


def _prepare_long(settings: Settings, today: date, target: Path) -> Scenario | None:
    client = PolymarketWebClient(settings.web_url)
    snapshot = client.snapshot()
    audit: dict = {"generation_id": snapshot.generation_id, "llm_calls": 0}
    # 오늘의 추적 기록은 보통 같은 날 숏폼 제작이 썼다. 없을 때만 여기서 쓴다.
    if not (ledger_dir(settings) / f"{today.isoformat()}.json").is_file():
        audit["watch"] = refresh_watch(settings, today, snapshot, client, PriceHistory())
    audit.setdefault("watch", {})
    tracked = _corner(settings, today, audit)
    if tracked:
        add_meanings(tracked, settings, today, audit)
        try:
            audit["llm_calls"] += 1
            deep, errors = write_deep(tracked, settings)
        except (HighlightError, LLMError) as exc:
            deep, errors = {}, [str(exc)]
        tracked = [{**view, "deep": deep.get(str(view["event_id"]), ())} for view in tracked]
        if errors:
            audit["deep_skipped"] = [error[:300] for error in errors]
    interest = interest_trend(settings, today, count=settings.long_themes)
    schedule, stale = official_schedule(today, count=settings.long_schedule)
    if stale:
        audit["calendar_expired"] = stale
        logger.warning("일정 자료가 다음 주를 덮지 못합니다(assets/calendar.json 갱신): %s", ", ".join(stale))
    client.confirm(snapshot.generation_id)
    analysis, audit["analysis"] = build_analysis(settings, today, client, interest)
    audit.update(tracked=len(tracked), interest=interest, schedule=schedule, requests=dict(client.requests))
    write_json(target / "selection.json", audit)
    if not (tracked or interest or schedule or analysis["markets"]):
        return None
    scenario, dropped = _fit_long(
        analysis, settings.long_max_chars,
        lambda kept: build_long_scenario(snapshot.summary, tracked=tracked, interest=interest, schedule=schedule,
                                         production_date=today, analysis=kept))
    audit["trimmed"] = dropped
    audit["chars"] = sum(len(scene.narration) for scene in scenario.scenes)
    if dropped:
        logger.warning("롱폼이 %d자 상한을 넘어 뺀 토막: %s", settings.long_max_chars, ", ".join(dropped))
    write_json(target / "selection.json", audit)
    if stale:
        # 검수 원고에 남겨 운영자가 일정 파일을 갱신하게 한다.
        intro = scenario.scenes[0]
        scenario = replace(scenario, scenes=(replace(intro, evidence=(
            *intro.evidence, f"일정 자료 갱신 필요(assets/calendar.json): {', '.join(stale)}")), *scenario.scenes[1:]))
    scenario, pictures = attach_pictures(scenario, target, settings)
    write_json(target / "selection.json", {**audit, "pictures": pictures})
    return scenario


def produce_long(settings: Settings, *, production_date: date | None = None, force: bool = False) -> ProductionResult:
    """주 1회의 가로 영상을 만든다(운영자 승인 2026-11-30)."""
    today = production_date or datetime.now(settings.timezone).date()
    day = today.isoformat()
    target = long_dir(settings) / day
    with operation_lock(target, ".workflow.lock"):
        if (target / "review.json").is_file() and not force:
            return ProductionResult(status="already_produced", date=day)
        scenario = prepare_long(settings, today, target)
        if scenario is None:
            return ProductionResult(status="no_suitable_issues", date=day)
        result = produce_revision(scenario, long_metadata_for(scenario), target, settings)
        # 강제 재제작이 성공하면 예전 수정본이 아닌 새 원본을 검토한다.
        if (target / "workflow.json").exists():
            write_json(target / "workflow.json", {"current": "."})
        return result


def metadata_for(scenario: Scenario, long_url: str = "") -> dict[str, Any]:
    labels = [scene.title for scene in scenario.scenes if scene.kind == "consensus"]
    watched = [scene.title for scene in scenario.scenes if scene.kind == "watch"]
    return {
        "title": video_title(scenario.date),
        "description": (
            f"질문별 조건과 전체 컨센서스는 여기서 확인하세요 👉 {SITE_URL}\n{CONTACT_LINE}\n\n"
            + (f"한 주 흐름 전체판 👉 {long_url}\n\n" if long_url else "")
            + "참여가 활발하고 금융시장과 관련이 깊은 집단 예측 컨센서스 이슈를 골랐습니다.\n\n"
            + (f"계속 지켜보는 질문: {', '.join(watched)}\n" if watched else "")
            + f"오늘 다룬 이슈: {', '.join(labels)}\n"
            f"정보 기준 시각: {info_time(scenario.source_written_at)}\n"
            "확률은 해외 집단 예측 참여자들의 전망을 모은 값이며, 사실 확정이나 "
            "투자 조언이 아닙니다.\n\n#집단예측 #컨센서스 #경제전망 #Shorts"
        ),
        "tags": ["집단 예측", "컨센서스", "경제 전망", "경제", "지정학", "Shorts"],
    }


def produce_daily(
    settings: Settings,
    *,
    production_date: date | None = None,
    force: bool = False,
) -> ProductionResult:
    today = production_date or datetime.now(settings.timezone).date()
    # 예약 제작·강제 재제작이 업로드 중인 원본을 바꾸지 못하게 한다.
    with operation_lock(settings.output_dir / today.isoformat(), ".workflow.lock"):
        return _produce_daily(settings, today=today, force=force)


def _produce_daily(settings: Settings, *, today: date, force: bool) -> ProductionResult:
    day = today.isoformat()
    state = read_json(settings.state_file)
    previous = (state.get("days") or {}).get(day) if isinstance(state.get("days"), dict) else None
    if previous and not force:
        return ProductionResult(
            status="already_produced",
            date=day,
            video_path=previous.get("video_path"),
            review_path=previous.get("review_path"),
        )

    day_dir = settings.output_dir / day
    scenario = prepare_daily(settings, today, day_dir)
    if scenario is None:
        return ProductionResult(status="no_suitable_issues", date=day)
    video_path = day_dir / f"polymarket-{day}.mp4"
    scenario_path = day_dir / "scenario.json"
    metadata = metadata_for(scenario, latest_long_url(settings))

    with tempfile.TemporaryDirectory(prefix=f".{day}-", dir=settings.output_dir) as raw_work:
        work = Path(raw_work)
        audio = work / "narration.mp3"
        spoken = work / "narration.words.jsonl"
        synthesis_info: dict = {}
        scene_words = synthesize(
            [scene.narration for scene in scenario.scenes],
            audio_path=audio,
            words_path=spoken,
            voice=settings.tts_voice,
            rate=settings.tts_rate,
            ffmpeg_bin=settings.ffmpeg_bin,
            settings=settings, synthesis_info=synthesis_info,
        )
        measured = probe_duration(audio, ffprobe_bin=settings.ffprobe_bin)
        if measured > settings.max_duration_seconds:
            logger.warning(
                "내레이션 %.1f초가 허용 길이 %.0f초를 넘지만 원래 속도와 전체 음성을 유지합니다",
                measured, settings.max_duration_seconds,
            )
        duration = render_video(
            scenario,
            audio_path=audio,
            scene_words=scene_words,
            output_path=video_path,
            work_dir=work,
            font_path=find_font(),
            blender_bin=settings.blender_bin,
            ffprobe_bin=settings.ffprobe_bin,
            narration_gain=1.0 if synthesis_info.get("provider") == "elevenlabs" else 1.3,
        )

    write_json(day_dir / "production.json", {
        "voice": settings.tts_voice, "rate": settings.tts_rate,
        "synthesis": "continuous", "tts": synthesis_info,
    })
    scenario_payload = {**scenario.to_dict(), "duration_seconds": round(duration, 3)}
    write_json(scenario_path, scenario_payload)
    # 게시 문구와 멘트는 review.md 한 장에서 검수한다.
    script = write_review(
        day_dir, scenario=scenario, metadata=metadata, video=video_path,
        duration=duration, timezone=settings.timezone,
    )

    days = state.setdefault("days", {})
    days[day] = {
        "generation_id": scenario.generation_id,
        "produced_at": datetime.now(settings.timezone).isoformat(),
        "video_path": str(video_path),
        "review_path": str(script),
        "duration_seconds": round(duration, 3),
    }
    # 상태 파일이 끝없이 커지지 않도록 최근 90일만 보존한다.
    state["days"] = dict(sorted(days.items())[-90:])
    write_json(settings.state_file, state)
    # 강제 재제작이 성공하면 예전 수정본이 아닌 새 원본을 검토한다.
    if (day_dir / "workflow.json").exists():
        write_json(day_dir / "workflow.json", {"current": "."})
    # 생성 직후에는 review.md로 자연어 검수를 이어간다.
    return ProductionResult(
        status="pending_review",
        date=day,
        video_path=str(video_path),
        review_path=str(script),
    )
