from dataclasses import replace
from datetime import date

import pytest

from polymarket_shorts.config import Settings
from polymarket_shorts.pipeline import produce_daily


def test_daily_state_prevents_a_second_production(tmp_path):
    state_file = tmp_path / "state" / "published.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text(
        '{"days":{"2026-09-01":{"video_path":"already.mp4","review_path":"review.md"}}}',
        encoding="utf-8",
    )
    settings = replace(
        Settings.from_env(),
        output_dir=tmp_path / "output",
        state_file=state_file,
    )

    result = produce_daily(settings, production_date=date(2026, 9, 1))

    assert result.status == "already_produced"
    assert result.video_path == "already.mp4"
    assert result.review_path == "review.md"


def test_editorial_rejects_missing_sectors_before_generating_audio(tmp_path):
    import json
    import pytest
    from polymarket_shorts.pipeline import produce_editorial

    plan = tmp_path / "editorial.json"
    plan.write_text(json.dumps({"schema_version": 1, "scenes": []}), encoding="utf-8")
    with pytest.raises(ValueError, match="5개 분야"):
        produce_editorial(plan, Settings.from_env())


def test_daily_selection_audits_sources_and_bounds_model_calls(tmp_path, monkeypatch, issue_source):
    import json
    from polymarket_shorts import pipeline, highlights

    snapshot, candidate, detail, _, script = issue_source
    class Client:
        requests = {"details": 0, "news": 0}
        def __init__(self, url):
            pass
        def snapshot(self):
            return snapshot
        def detail(self, identity, generation):
            assert identity == "e1" and generation == "g1"
            self.requests["details"] += 1
            return detail
        def news(self, title, **kwargs):
            self.requests["news"] += 1
            return []
        def market_news(self):
            return [{"kind": "news", "title": "연준 위원, 10월 금리 동결 지지 발언", "text": "Fed official backs October hold",
                     "published_at": "2026-09-22T21:00:00+09:00", "market": "US", "source": "Wire", "url": ""},
                    {"kind": "news", "title": "코스피 상승 마감", "text": "", "published_at": "2026-09-23T08:00:00+09:00"}]
        def confirm(self, generation):
            assert generation == "g1"
    calls = []
    hook = "어제 연준 위원이 10월 금리 동결을 지지했다는 보도가 나왔습니다."
    def chat(settings, **kwargs):
        calls.append(kwargs)
        return ({"selected": [{"id": "e1", "relevance": 3, "timeliness": 2, "keywords": ["연준", "금리"],
                               "source_title": candidate["title"], "topic": "Fed Decision", "reason": candidate["selection"]["reason"]}]}
                if len(calls) == 1 else {"scripts": [{**script, "news_hook": hook, "hook_news_id": "market:1"}]})
    monkeypatch.setattr(pipeline, "PolymarketWebClient", Client)
    monkeypatch.setattr(highlights, "chat_json", chat)
    scenario = pipeline.prepare_daily(replace(Settings.from_env(), output_dir=tmp_path / "shorts"), date(2026, 9, 23), tmp_path)
    audit = json.loads((tmp_path / "selection.json").read_text(encoding="utf-8"))
    assert audit["llm_calls"] == len(calls) == 2
    assert audit["requests"] == {"details": 1, "news": 1}
    assert audit["watch"]["ledger"] == {"events": 1, "details": 0, "detail_failures": 0}
    # 종료까지 45일이 안 되는 판뿐이라 추적 후보도, 중요도를 묻는 모델 호출도 없다.
    assert audit["watch"]["tracking"]["eligible"] == 0 and audit["watch"]["tracking"]["llm_calls"] == 0
    assert audit["produced_issues"] == 1
    assert json.loads((tmp_path / "source.json").read_text(encoding="utf-8"))["issues"][0]["markets"][0]["id"] == "m1"
    assert len(scenario.scenes) == 3
    # 일반어 "금리"는 주체어에서 빠지고, 연준 기사만 원고 모델에 후보로 간다.
    sent = json.loads(calls[1]["user"])[0]["market_news"]
    assert [row["title"] for row in sent] == ["연준 위원, 10월 금리 동결 지지 발언"] and sent[0]["when"] == "어제"
    assert audit["market_news"] == {"pool": 2, "matched": {"e1": 1}}
    narration = scenario.scenes[1].narration
    # 숏폼은 설명 한 문장만 읽는다 — 보도가 있으면 해설 대신 보도다.
    assert narration.index(hook) < narration.index("참여자의") and script["context"] not in narration
    assert any(line.startswith("시의 뉴스(어제") for line in scenario.scenes[1].evidence)
    # 화면 칩 셋째 칸은 주제어다(일반어 "금리"는 선정 때 빠졌다).
    assert scenario.scenes[1].bullets[2] == "주제어 · 연준"


def test_script_over_the_shorts_length_drops_the_last_new_issue():
    from types import SimpleNamespace
    from polymarket_shorts import pipeline

    def build(issues, scripts):
        return SimpleNamespace(scenes=[SimpleNamespace(narration="가" * 400) for _ in issues])
    issues, scripts, audit = [{"id": i} for i in "abc"], [{"id": i} for i in "abc"], {"rejected": []}
    scenario = pipeline._fit(issues, scripts, audit, 1000, build)
    assert [row["id"] for row in issues] == [row["id"] for row in scripts] == ["a", "b"] and len(scenario.scenes) == 2
    assert audit["rejected"] == [{"id": "c", "reason": "대사 1200자가 쇼츠 길이 한도 1000자를 넘어 뺌"}]
    # 이슈 하나는 한도를 넘어도 남긴다.
    assert len(pipeline._fit([{"id": "a"}], [{"id": "a"}], audit, 300, build).scenes) == 1 and len(audit["rejected"]) == 1


def test_no_suitable_issues_does_not_synthesize_or_mark_day_complete(tmp_path, monkeypatch):
    from polymarket_shorts import pipeline
    monkeypatch.setattr(pipeline, "prepare_daily", lambda *a: None)
    def forbidden(*a, **kw):
        raise AssertionError("No issue must not generate audio")
    monkeypatch.setattr(pipeline, "synthesize", forbidden)
    settings = replace(Settings.from_env(), output_dir=tmp_path, state_file=tmp_path / "state.json")
    assert pipeline.produce_daily(settings).status == "no_suitable_issues"
    assert not settings.state_file.exists()


def test_failed_selection_records_error_and_does_not_fall_back_to_summary(tmp_path, monkeypatch, issue_source):
    import json
    import pytest
    from polymarket_shorts import pipeline
    from polymarket_shorts.highlights import HighlightError
    monkeypatch.setattr(pipeline.PolymarketWebClient, "snapshot", lambda self: issue_source[0])
    def reject(*a, **kw):
        raise HighlightError("bad selection")
    monkeypatch.setattr(pipeline, "select_issues", reject)
    with pytest.raises(HighlightError):
        pipeline.prepare_daily(replace(Settings.from_env(), output_dir=tmp_path / "shorts"), date(2026, 9, 23), tmp_path)
    audit = json.loads((tmp_path / "selection.json").read_text(encoding="utf-8"))
    assert audit["status"] == "failed" and audit["error"] == "bad selection"
    assert audit["llm_calls"] == 1
    assert not (tmp_path / "scenario.json").exists()


def test_prune_old_days_keeps_two_weeks_of_folders(tmp_path):
    from polymarket_shorts.pipeline import RETENTION_DAYS, prune_old_days

    output = tmp_path / "output"
    settings = replace(Settings.from_env(), output_dir=output, repeat_days=7)
    old, kept = output / "2026-09-15", output / "2026-09-16"
    for folder in (old, kept, output / "state", output / "watch"):
        (folder / "media").mkdir(parents=True)
        (folder / "media" / "video.mp4").write_bytes(b"x")

    removed = prune_old_days(settings, date(2026, 9, 29))

    assert RETENTION_DAYS == 14
    assert removed == [old]
    assert not old.exists()
    assert kept.is_dir() and (output / "state").is_dir()
    # 추적 기록은 제작일 폴더가 아니라 자기 보관 기간(`watch.LEDGER_RETENTION_DAYS`)을 따른다.
    assert (output / "watch").is_dir()


def test_prune_old_days_never_drops_folders_repeat_avoidance_reads(tmp_path):
    from polymarket_shorts.pipeline import prune_old_days

    output = tmp_path / "output"
    settings = replace(Settings.from_env(), output_dir=output, repeat_days=20)
    (output / "2026-09-10").mkdir(parents=True)
    (output / "2026-09-08").mkdir(parents=True)

    removed = prune_old_days(settings, date(2026, 9, 29))

    assert removed == [output / "2026-09-08"]
    assert (output / "2026-09-10").is_dir()


@pytest.mark.parametrize("render_fails", [False, True])
def test_force_reproduction_selects_new_root_only_after_success(tmp_path, monkeypatch, render_fails):
    from polymarket_shorts import pipeline
    from polymarket_shorts.core.storage import write_json
    from polymarket_shorts.scenario import Scenario, Scene
    from polymarket_shorts.workflow import current_target

    day = date(2026, 10, 6)
    settings = replace(Settings.from_env(), output_dir=tmp_path, state_file=tmp_path / "state.json",
                       visuals_enabled=False)
    root = tmp_path / day.isoformat()
    previous = root / "revisions" / "last-reviewed"
    previous.mkdir(parents=True)
    (previous / "review.md").write_text("previous reviewed scenario", encoding="utf-8")
    write_json(root / "workflow.json", {"current": "revisions/last-reviewed"})
    write_json(settings.state_file, {"days": {day.isoformat(): {"video_path": "old.mp4"}}})
    scenario = Scenario(day.isoformat(), "fresh-generation", "2026-10-06T09:00:00+09:00", (
        Scene(kind="intro", title="새 원고", kicker="도입", body="새 화면", narration="새로운 도입"),
        Scene(kind="outro", title="마무리", kicker="마무리", body="안내", narration="마무리 안내"),
    ))
    monkeypatch.setattr(pipeline, "prepare_daily", lambda *args: scenario)
    monkeypatch.setattr(pipeline, "synthesize", lambda *args, **kwargs: ())
    monkeypatch.setattr(pipeline, "probe_duration", lambda *args, **kwargs: 30)
    monkeypatch.setattr(pipeline, "find_font", lambda *args: None)

    def render(*args, **kwargs):
        assert current_target(root) == previous
        if render_fails:
            raise RuntimeError("mock renderer failed")
        kwargs["output_path"].write_bytes(b"new video")
        return 30

    monkeypatch.setattr(pipeline, "render_video", render)
    if render_fails:
        with pytest.raises(RuntimeError, match="mock renderer failed"):
            pipeline.produce_daily(settings, production_date=day, force=True)
        assert current_target(root) == previous
    else:
        result = pipeline.produce_daily(settings, production_date=day, force=True)
        assert result.status == "pending_review"
        assert current_target(root) == root
        assert "새로운 도입" in (root / "review.md").read_text(encoding="utf-8")
    assert (previous / "review.md").read_text(encoding="utf-8") == "previous reviewed scenario"


def _backfill_case(monkeypatch, select):
    from polymarket_shorts import pipeline

    kept = [{"id": "a", "sector": "macro", "topic_key": "fed"}]
    candidates = [*kept, {"id": "b", "sector": "equities", "topic_key": "coin"},
                  {"id": "c", "sector": "macro", "topic_key": "ecb"}, {"id": "d", "sector": "geopolitics", "topic_key": "fed"},
                  {"id": "e", "sector": "geopolitics", "topic_key": "iran"}, {"id": "f", "sector": "general", "topic_key": "ai"}]
    audit = {"selected": [kept[0], candidates[1]], "rejected": [{"id": "b", "reason": "원고 검증 실패(교정 후)"}],
             "llm_calls": 2}
    asked, written = [], []
    monkeypatch.setattr(pipeline, "select_issues", lambda rows, settings, **kw: asked.append((rows, kw)) or select(rows))

    def write(issues, total):
        written.append(total)
        return [issue for issue in issues if issue["id"] != "f"], [{"id": issue["id"]} for issue in issues
                                                                  if issue["id"] != "f"]
    result = pipeline._backfill(kept, [{"id": "a"}], 1, candidates, Settings.from_env(), audit,
                                lambda: None, lambda rows: list(rows), write)
    return result, audit, asked, written


def test_backfill_picks_from_unused_sectors_and_topics_and_splits_length_over_the_whole_video(monkeypatch):
    (issues, scripts), audit, asked, written = _backfill_case(monkeypatch, lambda rows: [rows[0]])
    rows, kwargs = asked[0]
    # 이미 고른 b·같은 분야 c·같은 주제 d는 빠지고, 빠진 수(1)만큼만 고른다.
    assert [row["id"] for row in rows] == ["e", "f"] and kwargs["maximum"] == 1
    assert [issue["id"] for issue in issues] == ["a", "e"] and [s["id"] for s in scripts] == ["a", "e"]
    assert written == [2] and audit["llm_calls"] == 3
    assert audit["backfill"] == {"missing": 1, "reserve": 2, "selected": ["e"], "produced": 1}


def test_failed_backfill_keeps_the_issues_that_passed(monkeypatch):
    from polymarket_shorts.highlights import HighlightError

    def fail(rows):
        raise HighlightError("선정 개수 또는 형식이 잘못됐습니다")
    (issues, scripts), audit, _, written = _backfill_case(monkeypatch, fail)
    assert [issue["id"] for issue in issues] == ["a"] and written == []
    assert audit["backfill"]["error"] == "선정 개수 또는 형식이 잘못됐습니다"
    # 채운 이슈가 다시 검증에서 빠지면 그대로 통과한 것만 남는다.
    (issues, _), audit, _, _ = _backfill_case(monkeypatch, lambda rows: [rows[1]])
    assert [issue["id"] for issue in issues] == ["a"] and audit["backfill"]["produced"] == 0


def _recovery_case(tmp_path, monkeypatch, issue_source, *, empty_twice=False, failure=None, stage="detail"):
    import json
    from polymarket_shorts import pipeline, highlights
    from polymarket_shorts.client import PolymarketWebClient, Snapshot

    snapshot, candidate, detail, _, script = issue_source
    candidates = [{**candidate, "id": identity} for identity in ("e1", "e2", "e3")]
    state = {"snapshots": 0, "selected": [], "maximum": [], "pool": 0, "sleeps": [], "failed": False}

    def fail_once(where):
        if failure and stage == where and not state["failed"]:
            state["failed"] = True
            raise failure

    class Client(PolymarketWebClient):
        def snapshot(self):
            state["snapshots"] += 1
            fail_once("snapshot")
            generation = f'g{state["snapshots"]}'
            return Snapshot({**snapshot.summary, "generation_id": generation}, snapshot.events, {})
        def _get(self, path):
            fail_once("detail")
            return {**detail, "id": path.rsplit("/", 1)[-1], "generation_id": f'g{state["snapshots"]}'}
        def confirm(self, generation):
            fail_once("confirm")
            assert generation == f'g{state["snapshots"]}'
        def news(self, *args, **kwargs):
            return []
        def market_news(self):
            state["pool"] += 1
            return [{"title": "연준 금리", "text": "Fed decision", "published_at": snapshot.summary["generated_at"]}]

    def select(rows, settings, *, rejected, maximum):
        state["selected"].append([row["id"] for row in rows])
        state["maximum"].append(maximum)
        identity = rows[0]["id"]
        bad = not failure and (len(state["selected"]) == 1 or empty_twice)
        return highlights.validate_selection({"selected": [{
            "id": identity, "source_title": candidate["title"], "topic": "unrelated oil" if bad else "Fed Decision",
            "relevance": 3, "timeliness": 2, "keywords": ["연준"], "reason": candidate["selection"]["reason"],
        }]}, rows, maximum or settings.new_issues, rejected=rejected)

    def write(issues, *args, **kwargs):
        assert all(issue["market_news"] for issue in issues)
        return [{**script, "id": issue["id"]} for issue in issues]

    monkeypatch.setattr(pipeline, "PolymarketWebClient", Client)
    monkeypatch.setattr(pipeline, "shortlist", lambda snapshot: (candidates, {}))
    monkeypatch.setattr(pipeline, "refresh_watch", lambda *args: {})
    monkeypatch.setattr(pipeline, "_corner", lambda *args: [])
    monkeypatch.setattr(pipeline, "select_issues", select)
    monkeypatch.setattr(pipeline, "write_issues", write)
    monkeypatch.setattr(pipeline, "sleep", state["sleeps"].append)
    settings = replace(Settings.from_env(), output_dir=tmp_path, visuals_enabled=False)

    def run():
        return pipeline.prepare_daily(settings, date(2026, 9, 23), tmp_path)
    def audit():
        return json.loads((tmp_path / "selection.json").read_text())
    return run, audit, state


def test_all_rejected_selection_reselects_and_loads_market_news(tmp_path, monkeypatch, issue_source):
    run, audit, state = _recovery_case(tmp_path, monkeypatch, issue_source)
    scenario = run()
    assert scenario.scenes[1].event_id == "e2"
    assert state["selected"] == [["e1", "e2", "e3"], ["e2", "e3"]]
    assert state["maximum"] == [3, 3] and state["pool"] == 1
    assert audit()["llm_calls"] == 3
    assert audit()["reselect"] == {"reserve": 2, "selected": ["e2"], "produced": 1}
    assert audit()["rejected"][0]["id"] == "e1"


def test_empty_reselection_stops_without_a_third_selection(tmp_path, monkeypatch, issue_source):
    run, audit, state = _recovery_case(tmp_path, monkeypatch, issue_source, empty_twice=True)
    assert run() is None
    assert audit()["status"] == "no_suitable_issues" and audit()["llm_calls"] == 2
    assert audit()["reselect"] == {"reserve": 2, "selected": [], "produced": 0}
    assert len(state["selected"]) == 2 and state["pool"] == 0
    assert not (tmp_path / "scenario.json").exists()


def test_generation_change_restarts_snapshot_including_gather(tmp_path, monkeypatch, issue_source):
    from polymarket_shorts.client import GenerationChanged
    for stage in ("snapshot", "detail", "confirm"):
        run, audit, state = _recovery_case(tmp_path / stage, monkeypatch, issue_source,
                                          failure=GenerationChanged("generation이 바뀌었습니다"), stage=stage)
        assert run().generation_id == "g2"
        assert state["snapshots"] == 2 and state["sleeps"] == [60]
        assert audit()["status"] == "script_ready" and len(audit()["generation_retries"]) == 1
        assert audit()["llm_calls"] == (2 if stage == "snapshot" else 3)


def test_other_source_error_does_not_retry(tmp_path, monkeypatch, issue_source):
    from polymarket_shorts.client import SourceError
    for stage in ("snapshot", "detail"):
        run, _, state = _recovery_case(tmp_path / stage, monkeypatch, issue_source,
                                      failure=SourceError("웹 API를 읽지 못했습니다"), stage=stage)
        with pytest.raises(SourceError, match="웹 API"):
            run()
        assert state["snapshots"] == 1 and state["sleeps"] == []
