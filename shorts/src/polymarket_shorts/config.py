from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
from zoneinfo import ZoneInfo

from dotenv import load_dotenv


PROJECT_DIR = Path(__file__).resolve().parents[2]
load_dotenv(PROJECT_DIR.parent / ".env")

# 설정 저장 방침은 봇·웹과 같다(`services/telegram_bot/core/config.py` 머리말). 루트 `.env`에는
# 비밀값(Cloudflare·Google 자격증명, YouTube 갱신 토큰)과 저장 경로(`STORAGE_DIR`)만 두고, 운영자가 조정하는
# 값(모델·음성·공개 범위·자동 승인 등)은 아래 `Settings`의 기본값으로 둔다 — 바꾸면 git에 남는다.


def _media_binary(executable: str) -> str:
    located = shutil.which(executable)
    if located:
        return located
    if executable == "blender":
        if os.name == "nt":
            root = Path(os.getenv("ProgramFiles", "C:/Program Files")) / "Blender Foundation"
            matches = sorted(root.glob("Blender */blender.exe"), reverse=True)
            if matches:
                return str(matches[0])
        return executable
    # WinGet 설치 직후에는 현재 프로세스의 PATH가 갱신되지 않는다. Gyan 패키지의
    # 실제 bin 경로를 찾아 새 터미널이나 앱 재시작 없이도 첫 렌더를 진행한다.
    local_app_data = os.getenv("LOCALAPPDATA", "").strip()
    if os.name == "nt" and local_app_data:
        package_root = Path(local_app_data) / "Microsoft" / "WinGet" / "Packages"
        matches = sorted(
            package_root.glob(f"Gyan.FFmpeg*/ffmpeg-*/bin/{executable}.exe"),
            reverse=True,
        )
        if matches:
            return str(matches[0])
    return executable


def _storage_dir() -> Path:
    """공유 저장소(`storage/`). 봇·웹과 같은 `STORAGE_DIR`을 읽는다(`code_guide.md`의
    「공유 저장소」). 비면 저장소 루트의 `storage/`다. 쇼츠 산출물은 `storage/shorts/`에
    두고, 봇의 텔레그램 `/shorts`가 이 CLI의 `--status`로 그 상태를 묻는다.
    """
    configured = os.getenv("STORAGE_DIR", "").strip()
    return Path(configured) if configured else PROJECT_DIR.parent / "storage"


@dataclass(frozen=True)
class Settings:
    output_dir: Path
    state_file: Path
    ffmpeg_bin: str = "ffmpeg"
    ffprobe_bin: str = "ffprobe"
    blender_bin: str = "blender"
    web_url: str = "https://nunchi.live"
    timezone: ZoneInfo = ZoneInfo("Asia/Seoul")
    max_duration_seconds: float = 150.0
    target_script_chars: int = 1000
    # 대사 글자 수 상한. 넘으면 마지막 새 이슈부터 뺀다(`pipeline._fit`). YouTube는 180초를 넘는 영상을 쇼츠로 받지
    # 않는데 길이를 업로드 때에야 재고 있어서, 2026-11-12 영상(대사 1,237자 · 189초)이 한 시간 검수 대기 뒤 거부됐다.
    # 실측(Jian 속도 1.12, 11/8~11/12 다섯 편): 글자당 0.145~0.153초. 1,100자는 약 168초이고, 글자당 0.163초까지
    # 180초 안이다. 음성이나 속도를 바꾸면 다시 잰다.
    max_script_chars: int = 1100
    # 숏폼(매일)의 새 이슈 수. 이슈마다 해설 한 문장·선택지 둘만 읽어 약 220자다(운영자 승인 2026-11-30).
    new_issues: int = 3
    # 예약 제작의 요일(운영자 지시 2026-12-01): 숏폼은 월~금, 토요일은 롱폼, 일요일은 영상 없이 추적 기록만 남긴다.
    long_weekday: int = 5
    off_weekday: int = 6
    # 롱폼 원고 상한(자). ElevenLabs 월 85,312자(Starter, 2026-12-01 조회) 안에 들게 잡았다. 과금은 발음용 원고라 원고의
    # 약 1.05배다 — 평일 숏폼 23편 × 1,170자 + 토요일 5편 × 7,900자 ≈ 66,400자이고 남는 몫은 수정·재제작에 쓴다.
    long_max_chars: int = 7500
    # 롱폼(주 1회)에 담는 양: 관심 추이의 주제 수, 다음 주 일정 수.
    long_themes: int = 5
    long_schedule: int = 6
    tts_voice: str = "ko-KR-SunHiNeural"
    # 기본 속도에 대한 상대 조정이다 — ElevenLabs는 elevenlabs_speed에 곱하고, SunHi(대체 음성)는 그대로 쓴다.
    # 운영자 지시 2026-11-21: 전체 10% 빠르게(Jian 1.12 → 1.232). 2026-11-23 5% 늦춰 +5%(1.176). 2026-12-04 3% 더 늦춰 +2%(1.142).
    tts_rate: str = "+2%"
    elevenlabs_api_key: str = field(default="", repr=False)
    elevenlabs_voice: str = "KNy9usSxeZXzNA3l10Jy"  # Jian
    elevenlabs_model: str = "eleven_multilingual_v2"
    # 음성 톤(운영자 지시 2026-11-11: "과잉친절 같다, 전문성이 느껴지게 — 정확도를 조금 높이고 억양 변화를 조금
    # 줄여"). 그 전 값은 안정성 0.65·유사도 0.75였다. 안정성이 높을수록 억양 변화가 줄고, 유사도가 높을수록 원 음성에
    # 가깝고 또렷해진다. 속도도 1.16으로 올렸다가 운영자가 샘플을 듣고 되돌렸다(API 한도는 1.2).
    elevenlabs_speed: float = 1.12
    elevenlabs_stability: float = 0.75
    elevenlabs_similarity: float = 0.85
    visuals_enabled: bool = True
    # 질문마다 그리는 그림과, 그 그림에 사람·글자가 없는지 보는 검사 모델(Cloudflare Workers AI, `media.py`).
    # 그림 모델은 2026-11-10 실측으로 골랐다 — 같은 묘사 넷에 flux-1-schnell은 둘에 가짜 글자를 그렸고 이 모델은 없었다.
    image_model: str = "@cf/black-forest-labs/flux-2-klein-4b"
    # llava-1.5는 2026-11-20 폐기됐다(410). gemma-4(생각 끔)가 글자 넣은 그림을 "yes", 깨끗한 그림을 "no"로 1.3초에 가렸다.
    vision_model: str = "@cf/google/gemma-4-26b-a4b-it"
    editor_account_id: str = ""
    editor_api_token: str = field(default="", repr=False)
    # 이슈 선별·원고·자연어 편집 모델(Cloudflare Workers AI).
    # deepseek-v4-flash-0731은 2026-11-20 폐기됐다(410). 후속 v4.1-flash로 그날 후보로 원고까지 30초·호출 2번에 통과했다.
    # 2026-12-16: 1017판이 12-28 폐기 예정이라 1214판으로 바꿨다(같은 단가, 12/14·12/15 입력으로 원고 6/6 통과).
    editor_model: str = "@cf/deepseek-ai/deepseek-v4.1-flash-1214"
    # 추론 모델(deepseek-v4 등)의 reasoning_effort. "none"이면 생각 단계를 끈다 — 켜 두면
    # 생각이 토큰 상한과 시간을 먹어 원고가 잘린다(실측 2026-09-28). 비우면 보내지 않는다.
    editor_reasoning_effort: str = "none"
    # 최근 며칠 안에 다룬 이벤트·주제는 후보에서 뺀다(매일 같은 이슈 반복 방지).
    repeat_days: int = 7
    # 웹 로그인과 같은 Google OAuth 클라이언트(웹 애플리케이션)다. YouTube 업로드 권한은 클라이언트가 아니라
    # 승인 때 요청하는 범위로 받는다 — 프로젝트에 YouTube Data API v3만 켜져 있으면 된다.
    # 롱폼의 국내 지수·환율·금리(한국은행 ECOS). 웹과 같은 루트 `.env`의 `ECOS_API_KEY`다.
    ecos_api_key: str = field(default="", repr=False)
    google_client_id: str = field(default="", repr=False)
    google_client_secret: str = field(default="", repr=False)
    youtube_refresh_token: str = field(default="", repr=False)
    youtube_privacy: str = "public"
    # 운영자 지시 2026-11-15: 쇼츠는 최신 30개를 유지한다.
    youtube_keep_shorts: int = 30
    youtube_category_id: str = "25"
    # 텔레그램에 원고를 전달한 뒤 검토 시간 동안 응답이 없으면 승인·업로드한다.
    auto_publish: bool = True
    review_timeout_minutes: int = 60

    @property
    def public_dir(self) -> Path:
        """공개 웹이 내보내는 `storage/public/`. 쇼츠 산출물(`storage/shorts/`)과 같은 공유 저장소에 있다."""
        return self.output_dir.parent / "public"

    def __post_init__(self) -> None:
        if type(self.review_timeout_minutes) is not int or not 1 <= self.review_timeout_minutes <= 1440:
            raise ValueError("review_timeout_minutes must be an integer from 1 to 1440")

    @classmethod
    def from_env(cls) -> "Settings":
        """`.env`에서는 비밀값과 저장 경로만 읽는다. 나머지는 위 기본값이다."""
        output_dir = _storage_dir() / "shorts"
        return cls(
            output_dir=output_dir,
            state_file=output_dir / "state" / "published.json",
            ffmpeg_bin=_media_binary("ffmpeg"),
            ffprobe_bin=_media_binary("ffprobe"),
            blender_bin=_media_binary("blender"),
            editor_account_id=os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip(),
            editor_api_token=os.getenv("CLOUDFLARE_WORKER_AI_API_TOKEN", "").strip(),
            elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY", "").strip(),
            ecos_api_key=os.getenv("ECOS_API_KEY", "").strip(),
            google_client_id=os.getenv("GOOGLE_CLIENT_ID", "").strip(),
            google_client_secret=os.getenv("GOOGLE_CLIENT_SECRET", "").strip(),
            youtube_refresh_token=os.getenv("SHORTS_YOUTUBE_REFRESH_TOKEN", "").strip(),
        )
