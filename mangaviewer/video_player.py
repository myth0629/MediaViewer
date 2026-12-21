"""내장 libmpv 영상 플레이어 위젯 (NVIDIA RTX VSR · 이어보기 · 플레이리스트 · 멀티 탭 지원)."""
from __future__ import annotations

import os
import random
import time

from PySide6.QtCore import QPoint, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QActionGroup, QColor, QFont
from PySide6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QSizePolicy,
                               QSlider, QStyle, QStyleOptionSlider, QToolButton, QToolTip,
                               QVBoxLayout, QWidget)

from . import icons, theme
from .db import Database
from .mpv_runtime import MpvEngine, is_mpv_installed, make_child_windows_mouse_transparent
from .videotools import play as play_external

_KEEP_PLAYLIST = object()


def fmt_duration(sec: float) -> str:
    s = max(0, int(sec or 0))
    h, r = divmod(s, 3600)
    m, s = divmod(r, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class SeekSlider(QSlider):
    """트랙 아무 곳이나 클릭해 즉시 탐색하고, 마우스 오버 시 시각을 미리 보여주는 슬라이더."""

    seek_requested = Signal(float)   # 0.0 ~ 1.0

    def __init__(self, parent=None):
        super().__init__(Qt.Orientation.Horizontal, parent)
        self.setRange(0, 10000)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.duration_sec = 0.0
        self._dragging = False

    def _ratio_at(self, x: float) -> float:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_Slider, opt, QStyle.SubControl.SC_SliderGroove, self
        )
        w = max(1, groove.width())
        return max(0.0, min(1.0, (x - groove.left()) / w))

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            r = self._ratio_at(e.position().x())
            self.setValue(int(round(r * self.maximum())))
            self.seek_requested.emit(r)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        r = self._ratio_at(e.position().x())
        if self.duration_sec > 0:
            tip = fmt_duration(r * self.duration_sec)
            QToolTip.showText(self.mapToGlobal(QPoint(int(e.position().x()), -28)), tip, self)
        if self._dragging:
            self.setValue(int(round(r * self.maximum())))
            self.seek_requested.emit(r)
            e.accept()
            return
        super().mouseMoveEvent(e)

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            r = self._ratio_at(e.position().x())
            self.setValue(int(round(r * self.maximum())))
            self.seek_requested.emit(r)
            e.accept()
            return
        super().mouseReleaseEvent(e)


class VideoSurface(QWidget):
    """libmpv 가 네이티브 D3D11 창으로 직접 렌더링하는 비디오 영역."""

    double_clicked = Signal()
    middle_clicked = Signal()
    side_nav = Signal(int)         # -1 이전 / +1 다음
    wheel_scrolled = Signal(int, bool)   # angleDelta().y(), shift/ctrl pressed
    mouse_moved = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        pal = self.palette()
        pal.setColor(self.backgroundRole(), QColor("#000000"))
        self.setPalette(pal)
        self.setAutoFillBackground(True)

    def mousePressEvent(self, e):
        if self.parentWidget():
            self.parentWidget().setFocus()
        if e.button() == Qt.MouseButton.LeftButton:
            e.accept()   # 한 번 클릭은 포커스만 잡고 일시정지하지 않음
        elif e.button() == Qt.MouseButton.MiddleButton:
            self.middle_clicked.emit()
            e.accept()
        elif e.button() == Qt.MouseButton.BackButton:
            self.side_nav.emit(-1)
            e.accept()
        elif e.button() == Qt.MouseButton.ForwardButton:
            self.side_nav.emit(+1)
            e.accept()

    def mouseDoubleClickEvent(self, e):
        if e.button() in (Qt.MouseButton.BackButton, Qt.MouseButton.ForwardButton):
            self.side_nav.emit(-1 if e.button() == Qt.MouseButton.BackButton else +1)
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            self.double_clicked.emit()
            e.accept()

    def mouseMoveEvent(self, e):
        self.mouse_moved.emit()
        super().mouseMoveEvent(e)

    def wheelEvent(self, e):
        dy = e.angleDelta().y()
        if dy != 0:
            mod = bool(e.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier))
            self.wheel_scrolled.emit(dy, mod)
            e.accept()


class VideoPlayerWidget(QWidget):
    closed = Signal()
    video_changed = Signal(dict)
    played_counted = Signal(int, int, float)     # video_id, play_count, last_played
    position_saved = Signal(int, float)         # video_id, position_sec
    favorite_changed = Signal(int, bool)
    fullscreen_requested = Signal()
    status_message = Signal(str)

    def __init__(self, db: Database, settings, parent=None, pool_provider=None):
        super().__init__(parent)
        self.db = db
        self.s = settings
        self._pool_provider = pool_provider
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.video: dict | None = None
        self.playlist: list[dict] | None = None
        self._engine: MpvEngine | None = None
        self._pending_play_count: int | None = None   # 파일이 실제로 열리면 올릴 재생 횟수 (video id)
        self._position = 0.0
        self._duration = 0.0
        self._paused = True
        self._muted = False
        self._speed = 1.0
        self._loop_one = False
        self._vw = 0
        self._vh = 0
        self._vsr_status = "HW D3D11"
        self._tracks: list[dict] = []
        self._fullscreen = False
        self._rand_history: list[int] = []
        self._rand_pos = -1
        self._rand_seen: set[int] = set()
        self._last_saved_pos = -1.0

        # ── 상단 바 ───────────────────────────────────────
        self.top = QFrame(objectName="readerTop")
        tl = QHBoxLayout(self.top)
        tl.setContentsMargins(10, 6, 10, 6)
        tl.setSpacing(6)
        tl.addWidget(self._btn("영상", self.close_player, "영상 목록으로 돌아가기 (Esc)", icon_name="arrow_left"))

        self.title = QLabel()
        tf = self.title.font(); tf.setPixelSize(13.5); tf.setWeight(QFont.Weight.DemiBold); self.title.setFont(tf)
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        tl.addWidget(self.title, 1)

        self.vsr_btn = self._btn("RTX VSR", self.toggle_vsr, "NVIDIA RTX VSR 켜기/끄기 (U)  ·  화살표로 배율 선택",
                                 checkable=True, icon_name="sparkle")
        self.vsr_btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.vsr_menu = QMenu(self)
        self.vsr_menu.aboutToShow.connect(self._fill_vsr_menu)
        self.vsr_btn.setMenu(self.vsr_menu)
        tl.addWidget(self.vsr_btn)

        self.speed_btn = self._btn("1.0×", None, "재생 배속 (Z 느리게 / X 1배 / C 빠르게)")
        self.speed_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.speed_menu = QMenu(self)
        self.speed_menu.aboutToShow.connect(self._fill_speed_menu)
        self.speed_btn.setMenu(self.speed_menu)
        tl.addWidget(self.speed_btn)

        self.track_btn = self._btn("", None, "자막 · 오디오 트랙 선택", icon_name="subtitles")
        self.track_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.track_menu = QMenu(self)
        self.track_menu.aboutToShow.connect(self._fill_track_menu)
        self.track_btn.setMenu(self.track_menu)
        tl.addWidget(self.track_btn)

        self.loop_btn = self._btn("", self.toggle_loop, "현재 영상 반복 재생 (L)", checkable=True, icon_name="repeat")
        tl.addWidget(self.loop_btn)
        self.shuffle_btn = self._btn("", self.toggle_random_video, "랜덤 다음 영상 (R)", checkable=True, icon_name="shuffle")
        tl.addWidget(self.shuffle_btn)
        self.fav_btn = self._btn("", self.toggle_favorite, "즐겨찾기", icon_name="star")
        tl.addWidget(self.fav_btn)
        tl.addWidget(self._btn("", self.open_in_external, "외부 플레이어(팟플레이어)로 열기", icon_name="external"))
        self.pin_btn = self._btn("", self.toggle_pin_bars,
                                 "상·하단 바 고정 (켜면 전체 화면에서 자동 숨기지 않음)",
                                 checkable=True, icon_name="pin")
        tl.addWidget(self.pin_btn)
        tl.addWidget(self._btn("", self.fullscreen_requested.emit,
                               "전체 화면 (Enter / F11 / 더블클릭)", icon_name="fullscreen"))

        # ── 비디오 영역 ──────────────────────────────────
        self.surface = VideoSurface(self)
        self.surface.double_clicked.connect(self.fullscreen_requested.emit)
        self.surface.middle_clicked.connect(self.toggle_bars)
        self.surface.side_nav.connect(self.open_sibling)
        self.surface.wheel_scrolled.connect(self._on_wheel)
        self.surface.mouse_moved.connect(self._on_mouse_moved)

        # ── 하단 바 ───────────────────────────────────────
        self.bottom = QFrame(objectName="readerBottom")
        bl = QHBoxLayout(self.bottom)
        bl.setContentsMargins(12, 7, 12, 7)
        bl.setSpacing(8)

        self.prev_btn = self._btn("", lambda: self.open_sibling(-1), "이전 영상 ([ / 마우스 뒤로)", icon_name="prev_vol")
        self.play_btn = self._btn("", self.toggle_pause, "재생 / 일시정지 (Space)", icon_name="play")
        self.next_btn = self._btn("", lambda: self.open_sibling(+1), "다음 영상 (] / 마우스 앞으로)", icon_name="next_vol")
        self.seek_slider = SeekSlider(self)
        self.seek_slider.seek_requested.connect(self._on_seek_ratio)

        self.time_label = QLabel("0:00 / 0:00", objectName="pagePill")
        self.time_label.setMinimumWidth(104)
        self.time_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.mute_btn = self._btn("", self.toggle_mute, "음소거 (M)", icon_name="volume")
        self.vol_slider = QSlider(Qt.Orientation.Horizontal)
        self.vol_slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.vol_slider.setRange(0, 130)
        self.vol_slider.setFixedWidth(78)
        self.vol_slider.setValue(self.s.video_volume)
        self.vol_slider.setToolTip("볼륨 (↑/↓ 또는 마우스 휠)")
        self.vol_slider.valueChanged.connect(self._on_vol_slider)

        self.badge_label = QLabel("HW D3D11", objectName="methodBadge")
        self.badge_label.setMinimumWidth(148)
        self.badge_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        bl.addWidget(self.prev_btn)
        bl.addWidget(self.play_btn)
        bl.addWidget(self.next_btn)
        bl.addWidget(self.seek_slider, 1)
        bl.addWidget(self.time_label)
        bl.addWidget(self.mute_btn)
        bl.addWidget(self.vol_slider)
        bl.addWidget(self.badge_label)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(self.top)
        lay.addWidget(self.surface, 1)
        lay.addWidget(self.bottom)

        # 토스트 & 타이머
        self.toast = QLabel(self, objectName="toast")
        self.toast.hide()
        self._toast_timer = QTimer(self, singleShot=True)
        self._toast_timer.timeout.connect(self.toast.hide)

        self._hide_bars_timer = QTimer(self, singleShot=True, interval=2600)
        self._hide_bars_timer.timeout.connect(self._auto_hide_bars)

        self._save_timer = QTimer(self, interval=5000)
        self._save_timer.timeout.connect(self.save_position)

        self._transparent_timer = QTimer(self, singleShot=True, interval=180)
        self._transparent_timer.timeout.connect(
            lambda: make_child_windows_mouse_transparent(int(self.surface.winId()))
        )

        self._sync_controls()

    def _btn(self, text, slot, tip="", checkable=False, icon_name: str | None = None):
        b = QToolButton(text=text)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.setCheckable(checkable)
        b.setToolTip(tip)
        b.setAutoRaise(True)
        b.setIconSize(QSize(15, 15))
        if icon_name:
            b.setIcon(icons.icon(icon_name))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon if text
                                 else Qt.ToolButtonStyle.ToolButtonIconOnly)
        if slot:
            b.clicked.connect(slot)
        return b

    # ── 엔진 수명 주기 ────────────────────────────────────
    def _ensure_engine(self) -> bool:
        if self._engine is not None:
            return True
        if not is_mpv_installed():
            return False
        try:
            eng = MpvEngine(
                int(self.surface.winId()),
                vsr_enabled=self.s.video_vsr_enabled,
                vsr_scale=self.s.video_vsr_scale,
                volume=self.s.video_volume,
                parent=self,
            )
        except Exception as e:
            self.show_toast(f"내장 플레이어 초기화 실패: {e}", 5000)
            return False
        eng.position_changed.connect(self._on_position)
        eng.duration_changed.connect(self._on_duration)
        eng.paused_changed.connect(self._on_paused)
        eng.volume_changed.connect(self._on_volume)
        eng.mute_changed.connect(self._on_mute)
        eng.speed_changed.connect(self._on_speed)
        eng.video_size_changed.connect(self._on_video_size)
        eng.file_loaded.connect(self._on_file_loaded)
        eng.end_file.connect(self._on_end_file)
        eng.eof_reached.connect(self._on_eof)
        eng.tracks_changed.connect(self._on_tracks)
        eng.vsr_active_changed.connect(self._on_vsr_status)
        eng.start()
        self._engine = eng
        self._paused = eng.get_flag("pause", False)
        self._transparent_timer.start()
        return True

    def shutdown_engine(self):
        """libmpv 인스턴스를 완전히 종료 (런타임 삭제 전 또는 앱 종료 시)."""
        self._save_timer.stop()
        self.save_position()
        if self._engine is not None:
            eng, self._engine = self._engine, None
            eng.shutdown()

    # ── 열기 / 닫기 ──────────────────────────────────────
    def open_video(self, video: dict, start_sec: float | None = None, playlist=_KEEP_PLAYLIST,
                   count_play: bool = True, paused: bool = False, _keep_rand_history: bool = False) -> bool:
        self.save_position()
        if not os.path.exists(video["path"]):
            # 지워졌거나 옮겨진 파일: 검은 화면 대신 알리고, 재생 횟수도 올리지 않는다
            self.show_toast(f"파일을 찾을 수 없어요: {os.path.basename(video['path'])}", 4000)
            return False
        if not self._ensure_engine():
            return False
        if playlist is not _KEEP_PLAYLIST:
            self.playlist = list(playlist) if playlist else None
        self.video = dict(video)
        if not _keep_rand_history:
            vid = video["id"]
            self._rand_history = [vid]
            self._rand_pos = 0
            self._rand_seen = {vid}

        self._vw = int(video.get("width") or 0)
        self._vh = int(video.get("height") or 0)
        self._duration = float(video.get("duration") or 0.0)
        if start_sec is None:
            saved = float(video.get("last_position") or 0.0)
            if self._duration > 0 and saved >= self._duration * 0.95:
                saved = 0.0
            start_sec = saved
        self._position = max(0.0, float(start_sec))
        self._last_saved_pos = self._position
        self._tracks = []

        self.title.setText(video.get("title") or os.path.basename(video["path"]))
        self.seek_slider.duration_sec = self._duration
        self._update_time_label()
        self._update_badge()

        assert self._engine is not None
        self._paused = bool(paused)
        self._engine.set_loop_file(self._loop_one)
        self._engine.load_file(video["path"], start_sec=self._position, paused=paused)
        self._transparent_timer.start()
        self._save_timer.start()

        # 재생 횟수는 mpv 가 파일을 실제로 연 뒤(file_loaded)에 올린다.
        # 예전엔 열기 전에 올려서, 깨졌거나 없는 파일도 '봄'으로 표시됐다.
        self._pending_play_count = video["id"] if count_play else None

        self._sync_controls()
        self.video_changed.emit(self.video)
        self.setFocus()
        return True

    def pause_for_tab_switch(self):
        self.save_position()
        if self._engine and not self._paused:
            self._engine.set_paused(True)

    def release(self):
        self._save_timer.stop()
        self.save_position()
        self.video = None
        if self._engine:
            self._engine.stop()

    def wait_released(self, timeout: float = 2.0) -> bool:
        """release() 뒤 열려 있던 영상 파일이 실제로 닫힐 때까지 기다린다 (삭제 전에 호출)."""
        if self._engine is None:
            return True
        return self._engine.wait_idle(timeout)

    def close_player(self):
        self.pause_for_tab_switch()
        self.closed.emit()

    def save_position(self):
        if not self.video:
            return
        pos = self._position
        if self._duration > 15 and pos >= self._duration * 0.95:
            pos = 0.0
        if abs(pos - self._last_saved_pos) < 0.8 and pos > 0:
            return
        self._last_saved_pos = pos
        self.video["last_position"] = pos
        self.db.set_video_position(self.video["id"], pos)
        self.position_saved.emit(self.video["id"], pos)

    def current_position(self) -> float:
        return self._position

    # ── 엔진 시그널 핸들러 ────────────────────────────────
    def _count_pending_play(self):
        vid, self._pending_play_count = self._pending_play_count, None
        if vid is None or not self.video or self.video["id"] != vid:
            return
        now = time.time()
        self.db.mark_video_played(vid)
        self.video["play_count"] = int(self.video.get("play_count") or 0) + 1
        self.video["last_played"] = now
        self.played_counted.emit(vid, self.video["play_count"], now)

    def _on_end_file(self, reason: int, error: int):
        MPV_END_FILE_REASON_ERROR = 4
        if reason != MPV_END_FILE_REASON_ERROR or not self.video:
            return
        self._pending_play_count = None
        name = self.video.get("title") or os.path.basename(self.video["path"])
        self.title.setText(f"{name}  ·  열 수 없음")
        self.show_toast(f"영상을 열지 못했어요 (오류 {error})", 4000)

    def _on_file_loaded(self):
        self._count_pending_play()
        self._transparent_timer.start()
        if self._engine:
            self._paused = self._engine.get_flag("pause", self._paused)
            self.play_btn.setIcon(icons.icon("play" if self._paused else "pause"))
            self._engine.set_vsr(self.s.video_vsr_enabled, self.s.video_vsr_scale)

    def _on_position(self, pos: float):
        self._position = max(0.0, pos)
        if not self.seek_slider._dragging and self._duration > 0:
            self.seek_slider.blockSignals(True)
            self.seek_slider.setValue(int(round(min(1.0, self._position / self._duration) * self.seek_slider.maximum())))
            self.seek_slider.blockSignals(False)
        self._update_time_label()

    def _on_duration(self, dur: float):
        if dur > 0:
            self._duration = dur
            self.seek_slider.duration_sec = dur
            self._update_time_label()

    def _on_paused(self, paused: bool):
        self._paused = paused
        self.play_btn.setIcon(icons.icon("play" if paused else "pause"))
        if paused:
            self.save_position()

    def _on_volume(self, vol: float):
        iv = max(0, min(130, int(round(vol))))
        self.s.video_volume = iv
        self.vol_slider.blockSignals(True)
        self.vol_slider.setValue(iv)
        self.vol_slider.blockSignals(False)
        self._sync_mute_icon()

    def _on_mute(self, muted: bool):
        self._muted = muted
        self._sync_mute_icon()

    def _on_speed(self, speed: float):
        self._speed = speed
        self.speed_btn.setText(f"{speed:g}×")

    def _on_video_size(self, w: int, h: int):
        self._vw, self._vh = w, h
        self._update_badge()

    def _on_tracks(self, tracks: list):
        self._tracks = tracks

    def _on_vsr_status(self, active: bool, text: str):
        self._vsr_status = text
        self.vsr_btn.blockSignals(True)
        self.vsr_btn.setChecked(active)
        self.vsr_btn.blockSignals(False)
        self._update_badge()

    def _on_eof(self):
        if not self.video or self._loop_one:
            return
        self._position = 0.0
        self._last_saved_pos = -1.0
        self.save_position()
        if self.s.video_auto_next:
            nxt = self._sibling(+1)
            if nxt is not None:
                self.open_sibling(+1)
                return
        self.show_toast("재생이 끝났습니다", 2000)

    # ── 재생 제어 ────────────────────────────────────────
    def toggle_pause(self):
        if not self._engine:
            return
        cur = self._engine.get_flag("pause", self._paused)
        nxt = not cur
        self._paused = nxt
        self._engine.set_paused(nxt)
        self.play_btn.setIcon(icons.icon("play" if nxt else "pause"))
        self.show_toast("일시정지" if nxt else "▶ 재생", 700)

    def _on_seek_ratio(self, ratio: float):
        if self._engine and self._duration > 0:
            target = ratio * self._duration
            self._engine.seek(target, relative=False)
            self._position = target
            self._update_time_label()

    def seek_relative(self, delta: float):
        if not self._engine:
            return
        self._engine.seek(delta, relative=True)
        sign = "+" if delta > 0 else ""
        self.show_toast(f"{sign}{int(delta)}초", 700)

    def _on_vol_slider(self, val: int):
        self.s.video_volume = val
        if self._engine:
            self._engine.set_volume(val)
            if val > 0 and self._muted:
                self._engine.set_mute(False)
        self._sync_mute_icon()

    def adjust_volume(self, delta: int):
        nv = max(0, min(130, self.vol_slider.value() + delta))
        self.vol_slider.setValue(nv)
        self.show_toast(f"볼륨 {nv}%", 700)

    def toggle_mute(self):
        if not self._engine:
            return
        self._engine.set_mute(not self._muted)
        self.show_toast("음소거" if not self._muted else f"볼륨 {self.vol_slider.value()}%", 800)

    def set_speed(self, speed: float):
        speed = max(0.25, min(4.0, round(speed * 100) / 100))
        if self._engine:
            self._engine.set_speed(speed)
        self._speed = speed
        self.speed_btn.setText(f"{speed:g}×")
        self.show_toast(f"재생 속도 {speed:g}×", 900)

    def toggle_vsr(self):
        self.s.video_vsr_enabled = not self.s.video_vsr_enabled
        if self._engine:
            self._engine.set_vsr(self.s.video_vsr_enabled, self.s.video_vsr_scale)
        self._sync_controls()
        self.show_toast(
            f"RTX VSR 켬 (×{self.s.video_vsr_scale:g})" if self.s.video_vsr_enabled else "RTX VSR 끔 (HW D3D11)",
            1400,
        )

    def set_vsr_scale(self, scale: float):
        self.s.video_vsr_scale = float(scale)
        self.s.video_vsr_enabled = True
        if self._engine:
            self._engine.set_vsr(True, self.s.video_vsr_scale)
        self._sync_controls()
        self.show_toast(f"RTX VSR 배율 ×{scale:g}", 1200)

    def apply_vsr_settings(self):
        if self._engine:
            self._engine.set_vsr(self.s.video_vsr_enabled, self.s.video_vsr_scale)
        self._sync_controls()

    def toggle_loop(self):
        self._loop_one = not self._loop_one
        if self._engine:
            self._engine.set_loop_file(self._loop_one)
        self._sync_controls()
        self.show_toast("한 영상 반복 켬" if self._loop_one else "반복 끔", 1000)

    def toggle_random_video(self):
        self.s.random_volume = not self.s.random_volume
        if self.s.random_volume and self.video and not self._rand_history:
            vid = self.video["id"]
            self._rand_history = [vid]
            self._rand_pos = 0
            self._rand_seen = {vid}
        self._sync_controls()
        self.show_toast("랜덤 다음 영상 켬" if self.s.random_volume else "랜덤 다음 영상 끔", 1200)

    def toggle_favorite(self):
        if not self.video:
            return
        fav = not self.video.get("favorite")
        self.video["favorite"] = int(fav)
        self.db.set_video_favorite(self.video["id"], fav)
        self.favorite_changed.emit(self.video["id"], fav)
        self._sync_controls()
        self.show_toast("★ 즐겨찾기에 추가" if fav else "즐겨찾기에서 제거", 1200)

    def open_in_external(self):
        if not self.video:
            return
        self.pause_for_tab_switch()
        try:
            how = play_external([self.video["path"]], self.s.video_player)
            self.show_toast(f"{how}(으)로 열었습니다", 1800)
        except OSError as e:
            self.show_toast(f"외부 플레이어 실행 실패: {e}", 3000)

    # ── 이전 / 다음 영상 ──────────────────────────────────
    def _video_pool(self) -> list[dict]:
        if self.playlist:
            return self.playlist
        if self._pool_provider:
            pool = self._pool_provider()
            if pool:
                return pool
        return self.db.all_videos()

    def _sibling(self, step: int) -> dict | None:
        if not self.video:
            return None
        pool = self._video_pool()
        if self.s.random_volume:
            if step < 0:
                if self._rand_pos > 0:
                    return self.db.get_video(self._rand_history[self._rand_pos - 1])
                return None
            if self._rand_pos + 1 < len(self._rand_history):
                return self.db.get_video(self._rand_history[self._rand_pos + 1])
            cur_id = self.video["id"]
            cands = [v for v in pool if v["id"] != cur_id and v["id"] not in self._rand_seen]
            if not cands:
                self._rand_seen = {cur_id}
                cands = [v for v in pool if v["id"] != cur_id]
            return random.choice(cands) if cands else None
        ids = [v["id"] for v in pool]
        if self.video["id"] not in ids:
            return None
        j = ids.index(self.video["id"]) + step
        return pool[j] if 0 <= j < len(pool) else None

    def open_sibling(self, step: int):
        sib = self._sibling(step)
        if sib is None:
            if self.s.random_volume:
                self.show_toast("랜덤 이전 기록이 없습니다" if step < 0 else "다른 영상이 없습니다")
            else:
                self.show_toast("목록의 " + ("마지막" if step > 0 else "첫") + " 영상입니다")
            return
        sib = self.db.get_video(sib["id"]) or sib
        if self.s.random_volume:
            if step < 0:
                self._rand_pos -= 1
            elif self._rand_pos + 1 < len(self._rand_history):
                self._rand_pos += 1
            else:
                self._rand_history = self._rand_history[: self._rand_pos + 1]
                self._rand_history.append(sib["id"])
                self._rand_pos = len(self._rand_history) - 1
            self._rand_seen.add(sib["id"])
        self.open_video(sib, start_sec=0.0, _keep_rand_history=True)
        self.show_toast(sib["title"], 1600)

    # ── 메뉴 ─────────────────────────────────────────────
    def _fill_vsr_menu(self):
        m = self.vsr_menu
        m.clear()
        a_on = m.addAction("NVIDIA RTX VSR 사용 (U)")
        a_on.setCheckable(True)
        a_on.setChecked(self.s.video_vsr_enabled)
        a_on.triggered.connect(self.toggle_vsr)
        m.addSeparator()
        grp = QActionGroup(m)
        for sc, desc in ((1.5, "1.5× (가벼움 · 1440p→4K)"), (2.0, "2.0× (추천 · 720p/1080p→2배)")):
            a = m.addAction(desc)
            a.setCheckable(True)
            a.setChecked(abs(self.s.video_vsr_scale - sc) < 0.05)
            grp.addAction(a)
            a.triggered.connect(lambda _=False, v=sc: self.set_vsr_scale(v))

    def _fill_speed_menu(self):
        m = self.speed_menu
        m.clear()
        grp = QActionGroup(m)
        for sp in (0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 2.5, 3.0):
            a = m.addAction(f"{sp:g}×")
            a.setCheckable(True)
            a.setChecked(abs(self._speed - sp) < 0.01)
            grp.addAction(a)
            a.triggered.connect(lambda _=False, v=sp: self.set_speed(v))

    def _fill_track_menu(self):
        m = self.track_menu
        m.clear()
        subs = [t for t in self._tracks if t.get("type") == "sub"]
        auds = [t for t in self._tracks if t.get("type") == "audio"]

        m.addSection("자막")
        a_off = m.addAction("자막 끄기")
        a_off.setCheckable(True)
        a_off.setChecked(not any(t.get("selected") for t in subs))
        a_off.triggered.connect(lambda: self._select_track("sid", "no"))
        for t in subs:
            tid = t.get("id")
            label = " · ".join(str(x) for x in (t.get("title"), t.get("lang"), f"#{tid}") if x)
            a = m.addAction(label)
            a.setCheckable(True)
            a.setChecked(bool(t.get("selected")))
            a.triggered.connect(lambda _=False, i=tid: self._select_track("sid", str(i)))

        if auds:
            m.addSeparator()
            m.addSection("오디오")
            for t in auds:
                tid = t.get("id")
                label = " · ".join(str(x) for x in (t.get("title"), t.get("lang"), f"#{tid}") if x)
                a = m.addAction(label)
                a.setCheckable(True)
                a.setChecked(bool(t.get("selected")))
                a.triggered.connect(lambda _=False, i=tid: self._select_track("aid", str(i)))

    def _select_track(self, prop: str, val: str):
        if self._engine:
            self._engine.set_property_str(prop, val)
            self._tracks = self._engine.get_tracks()

    # ── 입력 ─────────────────────────────────────────────
    def _on_wheel(self, dy: int, seek_mod: bool):
        if seek_mod:
            self.seek_relative(5.0 if dy > 0 else -5.0)
        else:
            self.adjust_volume(5 if dy > 0 else -5)

    def _on_mouse_moved(self):
        if self._fullscreen and not self.s.pin_reader_bars:
            if not self.top.isVisible():
                self.top.setVisible(True)
                self.bottom.setVisible(True)
            self._hide_bars_timer.start()

    def _auto_hide_bars(self):
        if self._fullscreen and not self.s.pin_reader_bars and not self._paused:
            self.top.setVisible(False)
            self.bottom.setVisible(False)

    def set_fullscreen(self, fs: bool):
        self._fullscreen = fs
        self._hide_bars_timer.stop()
        vis = True if self.s.pin_reader_bars else (not fs)
        self.top.setVisible(vis)
        self.bottom.setVisible(vis)

    def toggle_pin_bars(self):
        self.s.pin_reader_bars = not self.s.pin_reader_bars
        if self.s.pin_reader_bars:
            self._hide_bars_timer.stop()
            self.top.setVisible(True)
            self.bottom.setVisible(True)
        self._sync_controls()
        self.show_toast("상·하단 바 고정 켬" if self.s.pin_reader_bars else "상·하단 바 고정 끔")

    def toggle_bars(self):
        if self.s.pin_reader_bars:
            self.top.setVisible(True)
            self.bottom.setVisible(True)
            return
        vis = not self.top.isVisible()
        self.top.setVisible(vis)
        self.bottom.setVisible(vis)

    def keyPressEvent(self, e):
        k = e.key()
        mod = e.modifiers()
        K = Qt.Key
        shift = bool(mod & Qt.KeyboardModifier.ShiftModifier)
        if k == K.Key_Escape:
            if self._fullscreen:
                self.fullscreen_requested.emit()
            else:
                self.close_player()
        elif k in (K.Key_Space, K.Key_K):
            self.toggle_pause()
        elif k == K.Key_Left:
            self.seek_relative(-30.0 if shift else -5.0)
        elif k == K.Key_Right:
            self.seek_relative(+30.0 if shift else +5.0)
        elif k == K.Key_Up:
            self.adjust_volume(+5)
        elif k == K.Key_Down:
            self.adjust_volume(-5)
        elif k == K.Key_M:
            self.toggle_mute()
        elif k == K.Key_U:
            self.toggle_vsr()
        elif k == K.Key_L:
            self.toggle_loop()
        elif k == K.Key_R:
            self.toggle_random_video()
        elif k in (K.Key_Z, K.Key_Minus):
            self.set_speed(self._speed - 0.25)
        elif k in (K.Key_X, K.Key_0):
            self.set_speed(1.0)
        elif k in (K.Key_C, K.Key_Plus, K.Key_Equal):
            self.set_speed(self._speed + 0.25)
        elif k == K.Key_Comma and self._engine:
            self._engine.frame_step(forward=False)
        elif k == K.Key_Period and self._engine:
            self._engine.frame_step(forward=True)
        elif k in (K.Key_BracketLeft, K.Key_PageUp):
            self.open_sibling(-1)
        elif k in (K.Key_BracketRight, K.Key_PageDown):
            self.open_sibling(+1)
        elif k in (K.Key_Return, K.Key_Enter, K.Key_F11):
            self.fullscreen_requested.emit()
        elif k == K.Key_Tab:
            self.toggle_bars()
        else:
            super().keyPressEvent(e)

    def focusNextPrevChild(self, nxt):
        return False

    # ── UI 동기화 ────────────────────────────────────────
    def _update_time_label(self):
        self.time_label.setText(f"{fmt_duration(self._position)} / {fmt_duration(self._duration)}")

    def _update_badge(self):
        res = f"{self._vh}p · " if self._vh > 0 else ""
        self.badge_label.setText(f"{res}{self._vsr_status}")
        tip = f"원본 해상도: {self._vw}×{self._vh}" if self._vw and self._vh else ""
        self.badge_label.setToolTip(f"{tip}\n엔진: libmpv · {self._vsr_status}".strip())

    def _sync_mute_icon(self):
        muted = self._muted or self.vol_slider.value() == 0
        self.mute_btn.setIcon(icons.icon("volume_mute" if muted else "volume"))

    def _sync_controls(self):
        self.vsr_btn.setChecked(self.s.video_vsr_enabled)
        self.loop_btn.setChecked(self._loop_one)
        self.shuffle_btn.setChecked(self.s.random_volume)
        self.pin_btn.setChecked(self.s.pin_reader_bars)
        fav = bool(self.video and self.video.get("favorite"))
        self.fav_btn.setIcon(icons.icon("star_filled", "#e8a33d") if fav else icons.icon("star"))
        self.play_btn.setIcon(icons.icon("play" if self._paused else "pause"))
        self._sync_mute_icon()
        self._update_badge()

    def show_toast(self, text: str, ms: int = 1600):
        self.toast.setText(text)
        self.toast.adjustSize()
        area = self.surface.geometry()
        self.toast.move(area.center().x() - self.toast.width() // 2, area.bottom() - self.toast.height() - 32)
        self.toast.raise_()
        self.toast.show()
        self._toast_timer.start(ms)
