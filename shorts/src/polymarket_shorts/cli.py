from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import date, datetime
import json
import logging
from pathlib import Path

from .config import Settings
from .review import ReviewError, read_script

# 제작 파이프라인(렌더·음성·LLM)은 제작 분기에서만 부른다. 텔레그램 봇이 1분마다 부르는 검토 감시
# (`--review-pending`·`--review-tick`)가 파이프라인 import에 호출당 0.4~0.6 CPU초를 쓰고 있었다
# (2026-11-04 실측, 하루 2,880번).


_GATES = (
    "accuracy", "plan", "review", "workflow", "browser", "status", "edit", "complete", "upload", "youtube_auth",
    "review_pending", "review_ack", "review_pause", "review_approve", "review_tick",
    "youtube_prune", "failure_ack", "scheduled", "watch", "track", "track_pin", "track_auto",
)


def main() -> None:
    parser = argparse.ArgumentParser(description="하루 한 편 Polymarket 컨센서스 쇼츠 제작")
    parser.add_argument("--date", help="제작일 YYYY-MM-DD, 기본값은 한국 날짜")
    parser.add_argument("--force", action="store_true", help="오늘 산출물이 있어도 다시 제작")
    parser.add_argument("--long", action="store_true", help="주간 롱폼만 지금 제작(요일과 무관)")
    parser.add_argument("--plan", type=Path, help="정제·검수된 editorial.json을 재요약 없이 영상화")
    parser.add_argument("--review", type=Path, metavar="DIR", help="산출물 폴더의 검수 원고를 출력")
    parser.add_argument("--workflow", type=Path, metavar="DIR", help="기존 산출물을 자연어로 검수하고 수정")
    parser.add_argument("--browser", type=Path, metavar="DIR", help="기존 산출물을 로컬 브라우저 패널에서 검수")
    parser.add_argument("--port", type=int, default=8765, help="브라우저 패널 포트, 기본값 8765")
    parser.add_argument("--interactive", action="store_true", help="영상 생성 후 대화형 검수·편집 시작")
    # 텔레그램 관리 패널(/shorts)이 하위 프로세스로 부르는 비대화형 명령. stdout에 JSON 한 줄.
    parser.add_argument("--accuracy", action="store_true", help="게시 질문 결과 정산과 요약 JSON")
    parser.add_argument("--status", action="store_true", help="최근 제작일의 제작·검수 상태 JSON")
    parser.add_argument("--edit", metavar="TEXT", help="최근 제작일의 현재 수정본을 자연어로 고치고 다시 렌더")
    parser.add_argument("--complete", action="store_true", help="최근 제작일의 현재 수정본을 검수 완료로 기록")
    parser.add_argument("--upload", nargs="?", const="latest", metavar="DIR", help="검수 완료된 현재 수정본 업로드")
    parser.add_argument("--youtube-prune", action="store_true", help="최신 게시본을 보존하고 오래된 쇼츠 정리")
    parser.add_argument("--youtube-auth", action="store_true", help="운영자 PC에서 최초 YouTube 승인")
    parser.add_argument("--review-pending", action="store_true", help="시나리오 검토 목록 JSON")
    parser.add_argument("--review-ack", metavar="TOKEN", help="원고 전달 성공 후 검토 시간 시작")
    parser.add_argument("--review-pause", metavar="TOKEN", help="자동 승인 대기 중단")
    parser.add_argument("--review-approve", metavar="TOKEN", help="해당 수정본 승인 및 업로드")
    parser.add_argument("--review-tick", action="store_true", help="검토 시간이 지난 수정본 업로드")
    parser.add_argument("--review-token", metavar="TOKEN", help="수정 대상 시나리오 식별자")
    parser.add_argument("--failure-ack", metavar="DATE", help="예약 제작 포기 알림을 전달했다고 기록")
    # systemd 타이머만 쓴다. 하루 시도 횟수를 세고 다 쓰면 재시작을 끊는다(attempts.py).
    parser.add_argument("--scheduled", action="store_true", help="매일 예약 제작(하루 두 번까지 시도)")
    # 영상 없이 추적 기록·주제만 지금 갱신한다. 매일 제작 때도 같은 일을 한다(watch.py).
    parser.add_argument("--watch", action="store_true", help="추적 주제를 지금 갱신하고 상태 JSON 출력")
    # 텔레그램 `/shorts track`이 부른다. 고정은 다음 갱신(매일 제작 또는 --watch) 때 반영된다.
    parser.add_argument("--track", action="store_true", help="추적 주제와 후보 순위 JSON")
    parser.add_argument("--track-pin", metavar="EVENT_ID", help="추적 주제로 고정")
    parser.add_argument("--track-auto", action="store_true", help="고정을 모두 풀고 자동 선정으로")
    args = parser.parse_args()
    if args.review_token and args.edit is None:
        parser.error("--review-token은 --edit와 함께 씁니다")
    chosen = [name for name in _GATES if getattr(args, name)]
    if len(chosen) > 1:
        parser.error("--accuracy, --plan, --review, --workflow, --browser, --status, --edit, --complete, --upload, --youtube-auth, --youtube-prune는 한 번에 하나만 씁니다")
    if args.long and (chosen or args.interactive):
        parser.error("--long은 --date, --force와만 함께 씁니다")
    if chosen and (args.date or args.force):
        parser.error(f"--{chosen[0]}은 --date, --force와 함께 쓸 수 없습니다")
    if args.interactive and chosen and chosen != ["plan"]:
        parser.error("--interactive는 일일 제작 또는 --plan과 함께 씁니다")
    if not 1 <= args.port <= 65535:
        parser.error("--port는 1부터 65535까지입니다")
    if not args.browser and args.port != 8765:
        parser.error("--port는 --browser와 함께 씁니다")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()
    try:
        if args.accuracy:
            from .accuracy import update
            print(json.dumps(update(settings), ensure_ascii=False))
            return
        if any((args.review_pending, args.review_ack, args.review_pause, args.review_approve, args.review_tick,
                args.failure_ack)):
            from . import approval, attempts
            if args.review_pending:
                result = {"items": approval.pending(settings), "failures": attempts.failures(settings)}
            elif args.failure_ack:
                result = attempts.acknowledge(settings, args.failure_ack)
            elif args.review_tick:
                result = {"items": approval.tick(settings)}
            elif args.review_ack:
                result = approval.acknowledge(settings, args.review_ack)
            elif args.review_pause:
                result = approval.pause(settings, args.review_pause)
            else:
                result = approval.approve(settings, args.review_approve)
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.watch:
            from .client import PolymarketWebClient, PriceHistory
            from .watch import refresh_watch
            client = PolymarketWebClient(settings.web_url)
            today = datetime.now(settings.timezone).date()
            print(json.dumps(refresh_watch(settings, today, client.snapshot(), client, PriceHistory()),
                             ensure_ascii=False))
            return
        if args.track or args.track_pin or args.track_auto:
            from . import corner, watch
            try:
                if args.track_pin:
                    watch.pin(settings, args.track_pin)
                elif args.track_auto:
                    watch.unpin(settings)
            except watch.WatchError as exc:
                raise SystemExit(str(exc)) from exc
            print(json.dumps(corner.status(settings), ensure_ascii=False))
            return
        if args.youtube_prune:
            from .youtube import latest_published, prune
            latest = latest_published(settings.output_dir)
            result = prune(settings, keep_id=latest["video_id"]) if latest else {
                "status": "skipped", "deleted": [], "kept": None, "reason": "게시된 쇼츠 기록이 없습니다"}
            print(json.dumps(result, ensure_ascii=False))
            return
        if args.youtube_auth:
            from .youtube import authorize
            print("SHORTS_YOUTUBE_REFRESH_TOKEN=" + authorize(settings))
            return
        if args.upload:
            from .status import latest_root
            from .youtube import upload
            root = latest_root(settings) if args.upload == "latest" else Path(args.upload).resolve()
            payload = upload(root, settings) if root else {"status": "not_reviewed", "video_id": None, "url": None}
            print(json.dumps(payload, ensure_ascii=False))
            return
        if args.status or args.edit is not None or args.complete:
            print(json.dumps(_panel(args, settings), ensure_ascii=False))
            return
        if args.workflow:
            from .workflow import interact
            interact(args.workflow, settings)
            return
        if args.browser:
            from .panel import serve
            serve(args.browser, settings, port=args.port)
            return
        if args.review:
            print(read_script(args.review.resolve()))
            return
        if args.long:
            payload = _produce_long(
                settings, production_date=date.fromisoformat(args.date) if args.date else None, force=args.force)
        elif args.scheduled:
            from .attempts import run
            payload = run(settings, lambda: _scheduled_today(settings))
        elif args.plan:
            from .pipeline import produce_editorial
            payload = asdict(produce_editorial(args.plan.resolve(), settings))
        elif args.interactive:
            from .pipeline import produce_daily, prune_old_days
            prune_old_days(settings, datetime.now(settings.timezone).date())
            payload = asdict(produce_daily(
                settings,
                production_date=date.fromisoformat(args.date) if args.date else None,
                force=args.force,
            ))
        else:
            payload = _produce_today(
                settings, production_date=date.fromisoformat(args.date) if args.date else None, force=args.force)
        if args.interactive and payload.get("video_path"):
            from .workflow import interact
            interact(Path(payload["video_path"]).parent, settings)
            return
    except ReviewError as exc:
        raise SystemExit(str(exc)) from exc
    print(json.dumps(payload, ensure_ascii=False))


def _produce_long(settings: Settings, *, production_date: date | None = None, force: bool = False) -> dict:
    from .pipeline import long_dir, produce_long

    result = asdict(produce_long(settings, production_date=production_date, force=force))
    result["approval"] = _queue_review(result, long_dir(settings) / result["date"], settings)
    return result


def _scheduled_today(settings: Settings) -> dict:
    """예약 제작(운영자 지시 2026-12-01): 월~금 숏폼, 토요일 롱폼, 일요일은 영상 없이 추적 기록만 남긴다.

    직접 실행(`/shorts run`, CLI)은 이 요일 규칙을 따르지 않는다.
    """
    day = datetime.now(settings.timezone).date()
    if day.weekday() == settings.long_weekday:
        return _with_upkeep(settings, lambda: _produce_long(settings, production_date=day))
    if day.weekday() == settings.off_weekday:
        def record() -> dict:
            from .client import PolymarketWebClient, PriceHistory
            from .watch import refresh_watch
            client = PolymarketWebClient(settings.web_url)
            refresh_watch(settings, day, client.snapshot(), client, PriceHistory())
            return {"status": "day_off", "date": day.isoformat()}
        return _with_upkeep(settings, record)
    return _produce_today(settings)


def _with_upkeep(settings: Settings, produce) -> dict:
    """제작 앞의 오래된 폴더 정리와 뒤의 컨센서스 정산."""
    from .pipeline import prune_old_days

    # 새로 렌더하기 전에 보관 기간이 지난 제작일 폴더부터 비워 디스크 여유를 만든다.
    prune_old_days(settings, datetime.now(settings.timezone).date())
    try:
        return produce()
    finally:
        try:
            from .accuracy import update
            update(settings)
        except Exception:
            logging.getLogger(__name__).warning("컨센서스 결과 정산 실패: 다음 실행에서 다시 확인합니다")


def _produce_today(settings: Settings, *, production_date: date | None = None, force: bool = False) -> dict:
    """숏폼 한 편을 만들어 검토 큐에 넣는다."""
    from .pipeline import produce_daily

    def produce() -> dict:
        payload = asdict(produce_daily(settings, production_date=production_date, force=force))
        payload["approval"] = _queue_review(payload, settings.output_dir / payload["date"], settings)
        return payload

    return _with_upkeep(settings, produce)


def _queue_review(payload: dict, root: Path, settings: Settings) -> dict | None:
    """새 영상만 검토 큐에 넣는다. 기존 영상은 배포·재실행만으로 자동 승인하지 않는다."""
    from .approval import register

    if payload.get("status") == "already_produced":
        from .workflow import current_target
        record_path = current_target(root) / "review.json"
        record = json.loads(record_path.read_text(encoding="utf-8")) if record_path.exists() else {}
        if not record.get("scenario_review_required"):
            return None
    elif payload.get("status") != "pending_review":
        return None
    return register(root, settings)


def _panel(args, settings: Settings) -> dict:
    from .review import complete_review, operation_lock
    from .status import current_status, latest_root
    from .workflow import current_target, revise

    if args.status:
        return current_status(settings)
    from . import approval
    token = getattr(args, "review_token", None)
    root = approval.resolve_root(settings, token) if token else latest_root(settings)
    if root is None or not ((root / "review.json").is_file() or (root / "workflow.json").is_file()):
        raise ReviewError("검수할 영상이 없습니다. 먼저 제작하세요")
    if args.complete:
        if (root / "approval.json").exists():
            raise ReviewError("시나리오 검토 번호로 승인하세요: --review-approve TOKEN")
        with operation_lock(root, ".workflow.lock"):
            complete_review(current_target(root))
            return current_status(settings, root=root)
    # 요청을 접수하면 모델 호출·렌더 전에 영속적으로 타이머를 멈춘다.
    # 실패 시 이전 원고가 자동 업로드되지 않도록 paused를 유지한다.
    gate_path = root / "approval.json"
    if gate_path.exists():
        gate = json.loads(gate_path.read_text(encoding="utf-8"))
        token = token or gate["token"]
        approval.pause(settings, token)
    _, summary = revise(root, args.edit, settings, expected_token=token)
    gate = approval.register(root, settings)
    return {**current_status(settings, root=root), "summary": summary, "approval": gate}


if __name__ == "__main__":
    main()
