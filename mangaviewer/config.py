"""앱 설정과 데이터 폴더 경로."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

APP_NAME = "MangaViewer"


def data_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        path = base / APP_NAME
    elif sys.platform == "darwin":
        path = Path.home() / "Library" / "Application Support" / APP_NAME
    else:
        path = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


@dataclass
class Settings:
    # 라이브러리
    view_mode: str = "grid"            # grid | list
    thumb_size: int = 160              # 표지 너비(px)
    sort_key: str = "title"            # title | author | mtime | added | read | views | progress
    sort_desc: bool = False

    # 리더
    page_mode: str = "single"          # single | double | webtoon
    direction: str = "rtl"             # rtl(일본 만화) | ltr
    fit_mode: str = "page"             # page | width | original
    cover_alone: bool = True           # 양면 보기에서 첫 페이지(표지)는 단독
    webtoon_width: int = 900           # 웹툰 모드 기본 폭(논리 px)
    prefetch: int = 2                  # 앞으로 미리 읽을 화면 수
    wheel_scroll_speed: float = 2.0    # 마우스 휠 스크롤 속도 배율 (0.5 ~ 5.0)
    slideshow_interval: float = 5.0    # 자동 넘김 간격(초)
    slideshow_next_volume: bool = True # 권이 끝나면 다음 권으로 이어서
    random_volume: bool = False        # 다음 권 넘길 때 랜덤으로 이동 (셔플)
    pin_reader_bars: bool = False      # 리더 상·하단 바 고정 (전체 화면·클릭 시 숨기지 않음)
    reader_thumbs_open: bool = False   # 리더 페이지 미리보기 사이드바 열림 여부

    # 업스케일
    upscale_enabled: bool = True
    vsr_enhance_all: bool = False      # 원본·축소 페이지에도 RTX VSR 화질 보정 적용
    upscale_backend: str = "auto"      # auto | vsr | lanczos
    vsr_quality: str = ""              # 비우면 자동 선택
    vsr_strength: float = 1.0
    max_upscale: float = 4.0           # 이 배율 이상은 업스케일하지 않음

    # 영상
    video_use_builtin: bool = True     # 내장 플레이어(libmpv · RTX VSR 지원) 사용
    video_vsr_enabled: bool = True     # 내장 플레이어 NVIDIA RTX VSR 활성화
    video_vsr_scale: float = 2.0       # RTX VSR 배율 (1.5 또는 2.0)
    video_volume: int = 80             # 내장 플레이어 기본 볼륨 (0~130)
    video_auto_next: bool = True       # 영상이 끝나면 목록의 다음 영상 자동 재생
    video_player: str = ""             # 외부 플레이어 지정 (비우면 팟플레이어 자동 감지)
    video_view_mode: str = "grid"
    video_thumb_size: int = 260
    video_sort_key: str = "title"
    video_sort_desc: bool = False
    last_tab: int = 0

    window_geometry: str = ""
    check_updates_on_start: bool = True
    extra: dict = field(default_factory=dict)

    @classmethod
    def path(cls) -> Path:
        return data_dir() / "settings.json"

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        try:
            raw = json.loads(cls.path().read_text(encoding="utf-8"))
            names = {f.name for f in fields(cls)}
            for k, v in raw.items():
                if k in names:
                    setattr(s, k, v)
        except (OSError, ValueError):
            pass
        return s

    def save(self) -> None:
        try:
            self.path().write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError:
            pass
