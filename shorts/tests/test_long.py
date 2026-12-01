"""주간 롱폼: 추적 주제의 한 주, 관심 추이, 다음 주 일정, 요일 판정, 검수·업로드 분리(운영자 지시 2026-11-30)."""
import json
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest

from conftest import requires_cjk_font
from polymarket_shorts import analysis, approval, cli, highlights, media, pipeline, render_long, tts, workflow, youtube
from polymarket_shorts.client import Snapshot
from polymarket_shorts.config import Settings
from polymarket_shorts.core.storage import write_json
from polymarket_shorts.pipeline import ProductionResult, long_metadata_for
from polymarket_shorts.scenario import build_long_scenario
from polymarket_shorts.tts import Word
from polymarket_shorts.weekly import CALENDAR, interest_trend, official_schedule
from test_corner import TODAY, _view

SUMMARY = {"generation_id": "g1", "generated_at": "2026-11-29T20:00:00+09:00"}
SUNDAY = date(2026, 11, 29)


def _settings(tmp_path):
    return replace(Settings.from_env(), output_dir=tmp_path / "shorts")


def _ledger(settings, day, volumes):
    write_json(settings.output_dir / "watch" / "ledger" / f"{day.isoformat()}.json", {"events": [
        {"id": identity, "topic_key": key, "volume": volume} for identity, (key, volume) in volumes.items()]})


def test_interest_trend_adds_up_a_week_of_new_participation_by_theme(tmp_path):
    settings = _settings(tmp_path)
    write_json(settings.output_dir / "watch" / "topics.json", {"importance": {
        "fed": {"theme": "연준 금리", "importance": 3}, "iran": {"theme": "미-이란 전쟁", "importance": 3},
        "alien": {"theme": "외계인", "importance": 0}}})
    base = {"f1": ("fed", 100e6), "f2": ("fed", 10e6), "i": ("iran", 50e6), "a": ("alien", 1e6)}
    _ledger(settings, SUNDAY - timedelta(days=14), base)
    _ledger(settings, SUNDAY - timedelta(days=7), {**base, "f1": ("fed", 110e6), "i": ("iran", 60e6)})
    _ledger(settings, SUNDAY, {"f1": ("fed", 130e6), "f2": ("fed", 15e6), "i": ("iran", 65e6), "a": ("alien", 90e6)})

    rows = interest_trend(settings, SUNDAY, count=5)

    # 중요도가 낮은 판은 세지 않는다. 지난주와는 두 주 모두 있는 판끼리 견준다.
    assert [(row["theme"], row["added"], row["previous"]) for row in rows] == [
        ("연준 금리", 25e6, 10e6), ("미-이란 전쟁", 5e6, 10e6)]
    assert rows[0]["share"] == 25 / 30 and rows[0]["change"] == 1.5 and rows[1]["change"] == -.5
    assert interest_trend(replace(settings, output_dir=tmp_path / "empty"), SUNDAY, count=5) == []


def test_official_schedule_reads_next_week_and_flags_expired_sources():
    rows, stale = official_schedule(date(2026, 12, 6), count=6)

    # 첫 롱폼(12/6)의 다음 주: 중국 물가, 연준, 미국 CPI. 날짜순이다.
    assert [(row["date"], row["name"]) for row in rows] == [
        ("2026-12-09", "미국 연준 금리 결정"), ("2026-12-09", "중국 소비자·생산자물가 발표"),
        ("2026-12-10", "미국 소비자물가(CPI) 발표")]
    assert rows[0]["source_name"] == "미 연준" and stale == []
    # 많으면 중요한 것부터 남긴다.
    assert [row["name"] for row in official_schedule(date(2026, 12, 6), count=2)[0]] == [
        "미국 연준 금리 결정", "미국 소비자물가(CPI) 발표"]
    # 중국·한국 자료는 2026년까지라 해를 넘기면 갱신을 알린다.
    assert official_schedule(date(2026, 12, 27), count=6)[1] == ["중국 국가통계국", "한국은행"]


def test_calendar_file_is_consistent():
    data = json.loads(CALENDAR.read_text(encoding="utf-8"))
    for row in data["events"]:
        day = date.fromisoformat(row["date"])
        assert day.weekday() < 5 and day <= date.fromisoformat(data["sources"][row["source"]]["covered_until"]), row
    assert len({(row["date"], row["name"]) for row in data["events"]}) == len(data["events"])


INTEREST = [{"theme": "연준 금리", "added": 23.3e6, "share": .48, "previous": 17.6e6, "change": .32},
            {"theme": "프랑스 대선", "added": 102e6, "share": .1, "previous": None, "change": None}]
SCHEDULE = [{"name": "미국 소비자물가 발표", "date": "2026-12-02", "source_name": "OMB"},
            {"name": "유럽 금리 결정", "date": "2026-12-02", "source_name": "ECB"},
            {"name": "연준 금리 결정", "date": "2026-12-09", "source_name": "미 연준"}]


def _long(issue_source=None):
    return build_long_scenario(SUMMARY, tracked=[_view(), _view(event_id="cpi", headline="미국 물가 상승률")],
                               interest=INTEREST, schedule=SCHEDULE, production_date=SUNDAY)


def test_long_video_runs_tracked_then_interest_then_schedule():
    scenario = _long()

    assert [scene.kind for scene in scenario.scenes] == ["intro", "watch", "watch", "interest", "schedule", "outro"]
    interest, schedule = scenario.scenes[3:5]
    assert "가장 많이 늘어난 주제는 연준 금리, 약 2,330만 달러입니다. 집계한 주제 전체의 48%입니다. 지난주보다 32% 늘었습니다." in interest.narration
    assert "두 번째는 프랑스 대선, 약 1억 200만 달러입니다." in interest.narration
    assert schedule.narration == ("마지막으로 다음 주 주요 일정입니다. 12월 2일 수요일, 미국 소비자물가 발표, 유럽 금리 결정. "
                                  "12월 9일 수요일, 연준 금리 결정.")
    description = long_metadata_for(scenario)["description"]
    assert "관심이 모인 주제: 연준 금리, 프랑스 대선" in description and "12.02 (수) 미국 소비자물가 발표" in description
    assert "일정 출처: OMB, ECB, 미 연준\n" in description
    assert workflow._scenario(json.loads(json.dumps(scenario.to_dict()))).scenes[3:5] == (interest, schedule)


@pytest.mark.parametrize("day,expected", [
    (date(2026, 12, 4), ["short"]), (date(2026, 12, 5), ["long"]), (date(2026, 12, 6), ["watch"]),
    (date(2026, 12, 7), ["short"])])
def test_schedule_makes_shorts_on_weekdays_a_long_on_saturday_and_nothing_on_sunday(tmp_path, monkeypatch, day, expected):
    from polymarket_shorts import accuracy, client, watch

    made = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(day.year, day.month, day.day, 20, tzinfo=tz)

    class Client:
        def __init__(self, url):
            pass
        def snapshot(self):
            return None

    def result(kind):
        def produce(settings, **kw):
            made.append(kind)
            return ProductionResult(status="no_suitable_issues", date=day.isoformat())
        return produce
    monkeypatch.setattr(cli, "datetime", Clock)
    monkeypatch.setattr(pipeline, "produce_daily", result("short"))
    monkeypatch.setattr(pipeline, "produce_long", result("long"))
    monkeypatch.setattr(pipeline, "prune_old_days", lambda *a: [])
    monkeypatch.setattr(accuracy, "update", lambda s: {})
    monkeypatch.setattr(client, "PolymarketWebClient", Client)
    monkeypatch.setattr(watch, "refresh_watch", lambda *a: made.append("watch"))

    payload = cli._scheduled_today(_settings(tmp_path))

    assert made == expected
    assert (payload["status"] == "day_off") == (expected == ["watch"])


def test_long_script_is_trimmed_to_the_voice_credit_limit():
    def build(kept):
        return build_long_scenario(SUMMARY, tracked=[], interest=[], schedule=SCHEDULE, production_date=SUNDAY,
                                   analysis=kept)
    items = [{**ANALYSIS["markets"][0], "market": market} for market in ("US", "KR", "CN", "JP", "EU")]
    analysis_all = {**ANALYSIS, "markets": items}
    full = sum(len(scene.narration) for scene in build(analysis_all).scenes)

    same, dropped = pipeline._fit_long(analysis_all, full, build)
    assert dropped == [] and sum(len(scene.narration) for scene in same.scenes) == full

    trimmed, dropped = pipeline._fit_long(analysis_all, full - 100, build)
    assert dropped and dropped == ["EU", "JP", "CN"][:len(dropped)]
    assert sum(len(scene.narration) for scene in trimmed.scenes) <= full - 100
    tight, dropped = pipeline._fit_long(analysis_all, 0, build)
    assert dropped == ["EU", "JP", "CN", "watch", "scenarios"]
    assert [scene.title for scene in tight.scenes if scene.kind == "market"] == [items[0]["headline"]] * 2
    assert analysis_all["theme"]["watch"]   # 원본은 바꾸지 않는다


def test_long_review_has_its_own_gate_and_the_short_links_the_latest_upload(tmp_path):
    settings = _settings(tmp_path)
    roots = (settings.output_dir / "2026-11-29", settings.output_dir / "long" / "2026-11-29")
    for root in roots:
        root.mkdir(parents=True)
        write_json(root / "review.json", {"status": "pending", "youtube": {}})
    short, long = (approval.register(root, settings) for root in roots)

    assert short["token"].startswith("2026-11-29-ko-") and long["token"].startswith("2026-11-29-long-")
    assert approval.resolve_root(settings, long["token"]) == roots[1].resolve()
    assert youtube._video_url("abc", True) == "https://www.youtube.com/watch?v=abc"
    assert pipeline.latest_long_url(settings) == ""
    write_json(roots[1] / "upload.json", {"revisions": {"r": {"video_id": "abc"}}})
    assert pipeline.latest_long_url(settings) == "https://www.youtube.com/watch?v=abc"


def test_deep_commentary_rejects_numbers_and_keeps_good_topics():
    views = [{"event_id": "fed"}, {"event_id": "iran"}]
    text = "결정은 단기 국채 금리를 거쳐 달러와 주식 밸류에이션에 차례로 닿을 수 있습니다"
    kept, errors = highlights.validate_deep({"topics": [
        {"id": "fed", "split": text, "check": "다음 고용 지표를 확인할 필요가 있습니다"},
        {"id": "iran", "split": text + " 25", "check": "다음 회담 일정을 확인할 필요가 있습니다"}]}, views)

    assert list(kept) == ["fed"] and len(kept["fed"]) == 2
    assert errors == ["주제 iran split에 숫자가 있습니다"]


def test_long_video_draws_only_a_screen_picture_for_each_tracked_topic(tmp_path, monkeypatch):
    from PIL import Image

    drawn = []
    monkeypatch.setattr(media, "_draw", lambda subject, size, settings: drawn.append(size) or Image.new("RGB", size))
    monkeypatch.setattr(media, "_flagged", lambda image, settings: [])
    settings = replace(_settings(tmp_path), editor_account_id="a", editor_api_token="t", visuals_enabled=True)

    made, _ = media.attach_pictures(_long(), tmp_path / "day", settings)

    assert all(scene.cut.endswith("-screen.jpg") for scene in made.scenes if scene.kind == "watch")
    assert drawn == [media.SCREEN_SIZE] * 2


@requires_cjk_font
def test_long_render_is_landscape_for_every_kind_of_scene(tmp_path, monkeypatch, cjk_font):
    from PIL import Image
    from polymarket_shorts import blender_render

    scenario = _long()
    words, clock = [], 0.0
    for scene in scenario.scenes:
        row = []
        for text in tts.spoken_text(scene.narration).split():
            row.append(Word(clock, clock + .3, text.strip(".,?")))
            clock += .4
        words.append(tuple(row))
        clock += 2
    composed, frames = {}, {}
    draw = render_long.render_long_frame

    def once(scene, path, **kw):
        # 장면마다 마지막에 불린 상태 하나씩만 실제로 그린다.
        key = (kw["index"], bool(kw["shown"]))
        if key not in frames:
            draw(scene, path, **kw)
            with Image.open(path) as image:
                frames[key] = (scene.kind, image.size)
    monkeypatch.setattr(render_long, "render_long_frame", once)
    monkeypatch.setattr(render_long, "probe_duration", lambda *a, **kw: clock)
    monkeypatch.setattr(render_long, "_caption_frame", lambda *a, **kw: None)
    monkeypatch.setattr(blender_render, "compose", lambda **kw: composed.update(kw))

    render_long.render_long_video(scenario, audio_path=tmp_path / "a.mp3", scene_words=words,
                                  output_path=tmp_path / "v.mp4", work_dir=tmp_path, font_path=cjk_font,
                                  blender_bin="blender", ffprobe_bin="ffprobe")

    assert composed["size"] == (1920, 1080)
    assert {size for _, size in frames.values()} == {(1920, 1080)}
    assert {kind for kind, _ in frames.values()} == {"intro", "watch", "interest", "schedule", "outro"}


def test_prepare_long_uses_every_source_and_records_it(tmp_path, monkeypatch):
    settings = _settings(tmp_path)

    class Client:
        requests = {}
        def __init__(self, url):
            pass
        def snapshot(self):
            return Snapshot(SUMMARY, (), {})
        def confirm(self, generation):
            pass

    monkeypatch.setattr(pipeline, "PolymarketWebClient", Client)
    monkeypatch.setattr(pipeline, "refresh_watch", lambda *a: {})
    monkeypatch.setattr(pipeline, "build_corner", lambda s, today: ([_view()], {"llm_calls": 0}))
    monkeypatch.setattr(pipeline, "add_meanings", lambda views, *a: [view.update(meaning=None) for view in views])
    monkeypatch.setattr(pipeline, "write_deep", lambda views, s: ({"fed": ("갈림 문장입니다", "확인 문장입니다")}, []))
    monkeypatch.setattr(pipeline, "interest_trend", lambda *a, **kw: INTEREST)
    monkeypatch.setattr(pipeline, "official_schedule", lambda *a, **kw: (SCHEDULE, ["한국은행"]))
    monkeypatch.setattr(pipeline, "build_analysis", lambda *a: ({"prices": {}, "markets": [], "theme": None},
                                                                 {"llm_calls": 0}))
    monkeypatch.setattr(pipeline, "attach_pictures", lambda scenario, *a: (scenario, {}))

    scenario = pipeline.prepare_long(settings, TODAY, tmp_path)

    assert [scene.kind for scene in scenario.scenes] == ["intro", "watch", "interest", "schedule", "outro"]
    assert "갈림 문장입니다." in scenario.scenes[1].narration
    audit = json.loads((tmp_path / "selection.json").read_text(encoding="utf-8"))
    assert (audit["tracked"], len(audit["interest"]), len(audit["schedule"]), audit["llm_calls"]) == (1, 2, 3, 1)
    assert audit["calendar_expired"] == ["한국은행"] and "일정 자료 갱신 필요" in scenario.scenes[0].evidence[-1]


PRICES = {"ust10": {"name": "미 국채 10년", "kind": "rate", "first": 4.85, "last": 4.93, "first_day": "2026-11-24",
                    "last_day": "2026-12-01"},
          "kospi": {"name": "코스피", "kind": "index", "first": 4500.0, "last": 4725.0, "first_day": "2026-11-24",
                    "last_day": "2026-12-01"},
          "usdkrw": {"name": "원/달러", "kind": "level", "first": 1343.9, "last": 1333.7, "first_day": "2026-11-24",
                     "last_day": "2026-12-01"}}
ANALYSIS = {"prices": PRICES, "markets": [{
    "market": "US", "headline": "AI 급락 뒤 반등의 한 주", "points": ["AI 되돌림", "긴축 기대", "금리 상승"],
    "sentences": ["이번 주는 급락 뒤 반등으로 읽힙니다.", "주초에는 위험선호가 약했습니다."],
    "sentiment": [("2026-11-30", .2), ("2026-12-01", -.1)], "dates": ["2026-11-30"], "prices": [PRICES["ust10"]]}],
    "theme": {"theme": "연준 금리", "headline": "인상 기대의 한 주", "points": ["인상 우세"],
              "happened": ["물가 보도가 이어졌습니다."], "consensus": ["인상 쪽이 우세합니다."],
              "scenarios": ["동결이면 되돌림이 나올 수 있습니다."], "watch": ["고용지표를 확인해야 합니다."]}}


def test_long_video_puts_prices_markets_and_the_theme_before_the_tracked_questions():
    scenario = build_long_scenario(SUMMARY, tracked=[_view()], interest=INTEREST, schedule=SCHEDULE,
                                   production_date=SUNDAY, analysis=ANALYSIS)

    assert [scene.kind for scene in scenario.scenes] == [
        "intro", "prices", "market", "theme", "theme", "theme", "theme", "watch", "interest", "schedule", "outro"]
    prices, market = scenario.scenes[1:3]
    for part in ("미 국채 10년 금리는 4.93%로, 한 주 사이 8bp 올랐습니다.", "코스피는 4,725로, 한 주 동안 5.0% 올랐습니다.",
                 "원/달러 환율은 1,333.7원으로, 한 주 동안 10.2원 내렸습니다."):
        assert part in prices.narration, part
    assert prices.options[0] == ("미 국채 10년", "4.93%  +8bp", 1.0)
    assert market.narration.startswith("미국 시장입니다.") and "보고서 2026-11-30" in market.evidence[0]
    assert workflow._scenario(json.loads(json.dumps(scenario.to_dict()))).scenes[2] == market


def test_analysis_drops_numbers_that_are_not_in_the_material_and_advice():
    dropped = []
    kept = analysis.clean_sentences([
        "참여자의 53.5%가 인상을 내다보고 있습니다.", "참여자의 54%가 인상을 내다보고 있습니다.",
        "참여자의 70%가 인상을 내다보고 있습니다.", "지금은 이 종목을 매수할 기회로 보입니다.", "short",
        "외국인은 순매도를 이어 갔고 저가 매수세가 유입됐습니다."], {53.5}, dropped)

    assert kept == ["참여자의 53.5%가 인상을 내다보고 있습니다.", "참여자의 54%가 인상을 내다보고 있습니다.",
                    "외국인은 순매도를 이어 갔고 저가 매수세가 유입됐습니다."]
    assert [line.split(":")[0] for line in dropped] == ["재료에 없는 숫자", "권유·금지어", "형식"]


def test_weekly_prices_reads_official_sources_and_hides_the_key(tmp_path):
    import requests

    class Reply:
        def __init__(self, body=None, text=""):
            self.body, self.text = body, text
        def raise_for_status(self):
            pass
        def json(self):
            return self.body

    class Session:
        def get(self, url, **kwargs):
            if "treasury" in url:
                return Reply(text="Date,\"2 Yr\",\"10 Yr\"\n11/30/2026,4.74,4.93\n11/23/2026,4.59,4.85\n")
            if "0089000" in url:
                raise requests.ConnectionError("secret-key in url")
            return Reply({"StatisticSearch": {"row": [{"TIME": "20261124", "DATA_VALUE": "100"},
                                                     {"TIME": "20261201", "DATA_VALUE": "110"}]}})

    settings = replace(_settings(tmp_path), ecos_api_key="secret-key")
    prices, errors = analysis.weekly_prices(settings, date(2026, 12, 1), session=Session())

    assert (prices["ust10"]["first"], prices["ust10"]["last"]) == (4.85, 4.93)
    assert prices["kospi"]["last"] == 110 and "kosdaq" not in prices
    assert errors == ["ECOS 코스닥"] and "secret" not in str(errors)


def test_long_review_is_never_published_by_the_timer(tmp_path):
    settings = _settings(tmp_path)
    assert approval._manual(settings.output_dir / "long" / "2026-12-06")
    assert not approval._manual(settings.output_dir / "2026-12-06")


def test_long_tts_is_split_at_scene_boundaries():
    chunks = tts._chunks(["가" * 2000, "나" * 1400, "다" * 200, "라" * 3600])

    assert [len(chunk) for chunk in chunks] == [2, 1, 1]
    assert tts._chunks(["짧은 원고"] * 5) == [["짧은 원고"] * 5]
