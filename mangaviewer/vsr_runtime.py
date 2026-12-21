"""앱 내 RTX VSR 전용 런타임(%APPDATA%\\MangaViewer\\vsr_env) 설치·제거·검증 UI.

설치형 MangaViewer.exe(PyInstaller)에서도 Python/pip 없이 독립 실행형 uv 로
전용 Python 3.12 + PyTorch(cu128) + nvidia-vfx 를 %APPDATA%\\MangaViewer\\vsr_env 에 설치한다.
앱을 새 버전으로 업데이트해도 vsr_env 는 그대로 유지된다.
"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import threading
import urllib.request
import zipfile
from pathlib import Path

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QVBoxLayout)

from . import icons, theme
from .config import data_dir

UV_WIN_URL = "https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip"

# ── 경로 ──────────────────────────────────────────────────
def vsr_env_dir() -> Path:
    return data_dir() / "vsr_env"


def vsr_python() -> Path:
    if sys.platform == "win32":
        return vsr_env_dir() / "Scripts" / "python.exe"
    return vsr_env_dir() / "bin" / "python"


def vsr_helper_path() -> Path:
    return vsr_env_dir() / "_vsr_helper.py"


def uv_exe_path() -> Path:
    return data_dir() / "tools" / ("uv.exe" if sys.platform == "win32" else "uv")


def is_vsr_env_installed() -> bool:
    return vsr_python().is_file()


def _resolve_junctions(path: Path) -> Path:
    """디렉터리 junction/심볼릭 링크를 경로를 통과하지 않고(os.readlink) 실제 폴더로 바꾼다."""
    for _ in range(8):
        try:
            target = os.readlink(path)
        except (OSError, ValueError, NotImplementedError):
            break
        if target.startswith("\\\\?\\UNC\\"):
            target = "\\\\" + target[8:]
        elif target.startswith("\\\\?\\"):
            target = target[4:]
        nxt = Path(target)
        path = nxt if nxt.is_absolute() else path.parent / nxt
    return path


def _venv_home() -> Path | None:
    try:
        text = (vsr_env_dir() / "pyvenv.cfg").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        key, sep, val = line.partition("=")
        if sep and key.strip().lower() == "home" and val.strip():
            return Path(val.strip())
    return None


def vsr_launch() -> tuple[str, dict[str, str]]:
    """VSR 도우미를 띄울 인터프리터 경로와 추가 환경변수.

    uv 는 관리형 Python 을 cpython-3.12-… → cpython-3.12.16-… junction 으로 가리키고,
    vsr_env\\Scripts\\python.exe(uv 트램펄린)에도 그 junction 경로가 박혀 있다.
    앱 업데이트 직후처럼 설치 프로그램(Inno Setup)이 다시 띄운 앱은 RedirectionGuard 를 물려받아
    사용자가 만든 junction 을 통과하지 못하므로(ERROR_UNTRUSTED_MOUNT_POINT, 448) 트램펄린이 실패하고
    VSR 이 꺼진다. 그래서 Windows 에서는 junction 을 풀어 둔 실제 python.exe 를 직접 띄우고,
    트램펄린과 똑같이 __PYVENV_LAUNCHER__ 로 venv(vsr_env) 를 쓰게 한다.
    """
    venv_py = vsr_python()
    if sys.platform == "win32":
        home = _venv_home()
        if home is not None:
            base = _resolve_junctions(home) / "python.exe"
            if base.is_file():
                return str(base), {"__PYVENV_LAUNCHER__": str(venv_py)}
    return str(venv_py), {}


def fix_vsr_env_home() -> bool:
    """pyvenv.cfg 의 home 이 junction 이면 실제 폴더 경로로 고친다 (고쳤으면 True).

    home 이 junction 이면 RedirectionGuard 가 걸린 프로세스에서 표준 라이브러리를 찾지 못한다 (vsr_launch 참고).
    """
    if sys.platform != "win32":
        return False
    cfg = vsr_env_dir() / "pyvenv.cfg"
    try:
        text = cfg.read_text(encoding="utf-8")
    except OSError:
        return False
    lines = text.splitlines(keepends=True)
    changed = False
    for i, line in enumerate(lines):
        key, sep, val = line.partition("=")
        if not sep or key.strip().lower() != "home":
            continue
        home = Path(val.strip())
        real = _resolve_junctions(home)
        if real != home and (real / "python.exe").is_file():
            nl = "\r\n" if line.endswith("\r\n") else ("\n" if line.endswith("\n") else "")
            lines[i] = f"{key.rstrip()} = {real}{nl}"
            changed = True
    if changed:
        tmp = cfg.with_suffix(".cfg.tmp")
        tmp.write_text("".join(lines), encoding="utf-8")
        os.replace(tmp, cfg)
    return changed


def detect_nvidia_gpu() -> str:
    """nvidia-smi 로 NVIDIA GPU 이름을 감지 (없으면 빈 문자열)."""
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        p = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=flags, timeout=3,
        )
        if p.returncode == 0:
            lines = [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]
            return lines[0] if lines else ""
    except Exception:
        pass
    return ""


def remove_vsr_env() -> None:
    """설치된 VSR 전용 환경과 캐시를 제거해 디스크 공간을 확보."""
    for target in (vsr_env_dir(), data_dir() / "uv_cache"):
        if target.exists():
            shutil.rmtree(target, ignore_errors=False)


# ── 백그라운드 VSR 프로세스 스크립트 ────────────────────────
# stdin/stdout 이진 파이프로 프레임을 주고받아 PyInstaller 와 완전히 격리된 상태로 RTX VSR 실행.
HELPER_SCRIPT = r'''
import json
import struct
import sys
from contextlib import ExitStack


def _read_exact(stream, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def _ceil8(v):
    return max(8, ((v + 7) // 8) * 8)


def main():
    req_quality = sys.argv[1] if len(sys.argv) > 1 else ""
    req_strength = float(sys.argv[2]) if len(sys.argv) > 2 else 1.0
    out_b = sys.stdout.buffer
    in_b = sys.stdin.buffer

    try:
        import numpy as np
        import torch
        import nvvfx
        from PIL import Image

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA 를 사용할 수 없음 (RTX GPU 및 최신 GeForce 드라이버 필요)")
        qualities = [m for m in nvvfx.QualityLevel.__members__
                     if not m.startswith(("DENOISE_", "DEBLUR_"))]
        if not qualities:
            raise RuntimeError("사용 가능한 VSR 품질 모드가 없음")
        if req_quality in qualities:
            quality = req_quality
        else:
            quality = next((c for c in qualities if "BITRATE" in c and c.endswith("HIGH")), None) \
                or next((p for p in ("HIGH", "ULTRA", "MEDIUM") if p in qualities), qualities[0])
        device_index = torch.cuda.current_device()
        gpu_name = torch.cuda.get_device_name(device_index)
    except Exception as e:
        out_b.write((json.dumps({"ok": False, "error": str(e) or e.__class__.__name__}) + "\n").encode("utf-8"))
        out_b.flush()
        return

    out_b.write((json.dumps({
        "ok": True,
        "gpu": gpu_name,
        "quality": quality,
        "qualities": qualities,
    }) + "\n").encode("utf-8"))
    out_b.flush()

    LANCZOS = Image.Resampling.LANCZOS
    stack = None
    effect = None
    cur_size = None

    def close_effect():
        nonlocal stack, effect, cur_size
        if stack is not None:
            try:
                stack.close()
            except Exception:
                pass
        stack = effect = cur_size = None

    def ensure_effect(ow, oh):
        nonlocal stack, effect, cur_size
        if cur_size == (ow, oh) and effect is not None:
            return
        close_effect()
        st = ExitStack()
        ef = st.enter_context(nvvfx.VideoSuperRes(
            quality=nvvfx.QualityLevel[quality],
            strength=req_strength,
            device=device_index,
            image_encoding=nvvfx.ImageEncoding.RGB8,
        ))
        ef.output_width = ow
        ef.output_height = oh
        ef.load()
        stack, effect, cur_size = st, ef, (ow, oh)

    try:
        while True:
            hdr = _read_exact(in_b, 20)
            if not hdr:
                break
            sw, sh, dw, dh, is_gray = struct.unpack("<5I", hdr)
            if sw == 0:
                break
            ch = 1 if is_gray else 3
            raw = _read_exact(in_b, sw * sh * ch)
            if raw is None:
                break
            try:
                mode = "L" if is_gray else "RGB"
                img = Image.frombytes(mode, (sw, sh), raw)
                ow = _ceil8(max(dw, sw))
                oh = _ceil8(max(dh, sh))
                ensure_effect(ow, oh)
                arr = np.asarray(img.convert("RGB"))
                with torch.cuda.device(device_index):
                    t = torch.from_numpy(arr).to("cuda", non_blocking=True)
                    t = t.permute(2, 0, 1).float().div_(255.0).contiguous()
                    out_t = torch.from_dlpack(effect.run(t).image).clone()
                    if out_t.dtype != torch.uint8:
                        out_t = out_t.clamp_(0, 1).mul_(255.0).round_().to(torch.uint8)
                    out_arr = out_t.permute(1, 2, 0).contiguous().cpu().numpy()
                res = Image.fromarray(out_arr[..., :3], "RGB")
                if res.size != (dw, dh):
                    res = res.resize((dw, dh), LANCZOS)
                if is_gray:
                    res = res.convert("L")
                    och = 1
                else:
                    och = 3
                payload = res.tobytes()
                out_b.write(struct.pack("<3I", res.width, res.height, och))
                out_b.write(payload)
                out_b.flush()
            except Exception as e:
                err_b = (str(e) or e.__class__.__name__).encode("utf-8")
                out_b.write(struct.pack("<3I", 0, len(err_b), 0))
                out_b.write(err_b)
                out_b.flush()
    finally:
        close_effect()


if __name__ == "__main__":
    main()
'''


def ensure_helper_script() -> Path:
    p = vsr_helper_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists() or p.read_text(encoding="utf-8") != HELPER_SCRIPT:
        p.write_text(HELPER_SCRIPT, encoding="utf-8")
    return p


# ── 백그라운드 설치 작업자 ─────────────────────────────────
class VsrInstallWorker(QObject):
    step = Signal(str, int)    # 상태 문구, 진행률(0~100, -1 이면 불확정)
    log = Signal(str)
    finished = Signal(bool, str)

    def __init__(self):
        super().__init__()
        self._cancel = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    def start(self):
        threading.Thread(target=self._run, name="VsrInstaller", daemon=True).start()

    def cancel(self):
        self._cancel.set()
        with self._lock:
            if self._proc and self._proc.poll() is None:
                try:
                    self._proc.terminate()
                except OSError:
                    pass

    def _run_cmd(self, args: list[str], env: dict[str, str]):
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        p = subprocess.Popen(
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            creationflags=flags,
        )
        with self._lock:
            self._proc = p
        try:
            assert p.stdout is not None
            for line in p.stdout:
                if self._cancel.is_set():
                    p.terminate()
                    raise InterruptedError("설치를 취소했습니다.")
                s = line.rstrip()
                if s:
                    self.log.emit(s)
            rc = p.wait()
            if self._cancel.is_set():
                raise InterruptedError("설치를 취소했습니다.")
            if rc != 0:
                raise RuntimeError(f"명령이 실패했습니다 (종료 코드 {rc})")
        finally:
            with self._lock:
                self._proc = None

    def _ensure_uv(self) -> Path:
        exe = uv_exe_path()
        if exe.is_file():
            return exe
        if sys.platform != "win32":
            found = shutil.which("uv")
            if found:
                return Path(found)
            raise RuntimeError("Windows 환경에서만 자동 설치를 지원합니다.")

        self.step.emit("1/4 · 설치 도구(uv) 다운로드 중…", 0)
        self.log.emit(f"다운로드: {UV_WIN_URL}")
        req = urllib.request.Request(UV_WIN_URL, headers={"User-Agent": "MediaViewer"})
        buf = io.BytesIO()
        with urllib.request.urlopen(req, timeout=30) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if self._cancel.is_set():
                    raise InterruptedError("설치를 취소했습니다.")
                chunk = resp.read(65536)
                if not chunk:
                    break
                buf.write(chunk)
                done += len(chunk)
                if total > 0:
                    self.step.emit("1/4 · 설치 도구(uv) 다운로드 중…", int(done * 15 / total))
        exe.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(buf) as zf:
            for info in zf.infolist():
                if info.filename.lower().endswith("uv.exe"):
                    tmp = exe.with_suffix(".tmp")
                    tmp.write_bytes(zf.read(info))
                    os.replace(tmp, exe)
                    return exe
        raise RuntimeError("uv.exe 를 압축에서 찾지 못했습니다.")

    def _run(self):
        try:
            uv = self._ensure_uv()
            env = os.environ.copy()
            for k in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
                env.pop(k, None)
            env["UV_PYTHON_INSTALL_DIR"] = str(data_dir() / "uv_python")
            env["UV_CACHE_DIR"] = str(data_dir() / "uv_cache")
            env["UV_LINK_MODE"] = "copy"

            self.step.emit("2/4 · 전용 Python 3.12 환경 생성 중…", 20)
            self.log.emit("전용 Python 3.12 가상환경을 준비합니다…")
            self._run_cmd(
                [str(uv), "venv", "--python", "3.12", "--python-preference", "only-managed",
                 "--clear", str(vsr_env_dir())],
                env,
            )
            fix_vsr_env_home()

            py = vsr_python()
            self.step.emit("3/4 · PyTorch (CUDA 12.8) 다운로드 및 설치 중… (약 2.5GB)", -1)
            self.log.emit("PyTorch CUDA 12.8 패키지를 설치합니다. 네트워크 속도에 따라 2~5분 걸릴 수 있습니다…")
            self._run_cmd(
                [str(uv), "pip", "install", "--python", str(py),
                 "--index-url", "https://download.pytorch.org/whl/cu128",
                 "torch"],
                env,
            )

            self.step.emit("4/4 · NVIDIA VFX (RTX VSR) 설치 및 동작 확인 중…", 85)
            self.log.emit("nvidia-vfx 및 이미지 처리 패키지를 설치합니다…")
            self._run_cmd(
                [str(uv), "pip", "install", "--python", str(py),
                 "--index-url", "https://pypi.nvidia.com",
                 "--extra-index-url", "https://pypi.org/simple",
                 "nvidia-vfx>=0.2", "numpy", "Pillow"],
                env,
            )

            ensure_helper_script()
            self.log.emit("설치된 CUDA / RTX VSR 동작을 검증합니다…")
            # 실제 VSR 도우미와 같은 방식(vsr_launch)으로 띄워 검증한다
            check_py, extra_env = vsr_launch()
            self._run_cmd(
                [check_py, "-c",
                 "import torch, nvvfx; assert torch.cuda.is_available(), 'CUDA unavailable'; "
                 "print('GPU:', torch.cuda.get_device_name(0))"],
                {**env, **extra_env},
            )

            # 설치가 끝난 다운로드 캐시는 정리해 디스크 공간(~2.5GB)을 절약
            cache_dir = data_dir() / "uv_cache"
            if cache_dir.exists():
                shutil.rmtree(cache_dir, ignore_errors=True)

            self.step.emit("RTX VSR 설치 완료!", 100)
            self.finished.emit(True, "RTX VSR 런타임 설치가 완료되었습니다.")
        except InterruptedError as e:
            self.finished.emit(False, str(e))
        except Exception as e:
            self.finished.emit(False, f"설치 실패: {e}")


# ── 설치 진행 다이얼로그 ──────────────────────────────────
class VsrInstallDialog(QDialog):
    installed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("RTX VSR 설치")
        self.setMinimumSize(540, 400)
        theme.apply_dark_titlebar(self)
        self._worker: VsrInstallWorker | None = None
        self._done_ok = False

        gpu = detect_nvidia_gpu()
        head_row = QHBoxLayout()
        head_row.setSpacing(12)
        logo = QLabel()
        logo.setPixmap(icons.app_pixmap(42))
        head_row.addWidget(logo, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(3)
        self.status = QLabel("NVIDIA RTX Video Super Resolution 런타임 설치")
        f = self.status.font(); f.setBold(True); f.setPixelSize(14); self.status.setFont(f)
        gpu_txt = f"감지된 GPU: {gpu}" if gpu else "NVIDIA GPU 를 감지하지 못했습니다 (RTX 20 시리즈 이상 필요)"
        self.sub = QLabel(f"{gpu_txt}  ·  필요 용량 약 4~5GB (설치 후 캐시 자동 정리)")
        self.sub.setStyleSheet("color: #8c94a3; font-size: 12px;")
        self.sub.setWordWrap(True)
        col.addWidget(self.status)
        col.addWidget(self.sub)
        head_row.addLayout(col, 1)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()

        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.log_view.setPlainText(
            "앱 전용 폴더(%APPDATA%\\MangaViewer\\vsr_env)에 독립된 Python 3.12,\n"
            "PyTorch (CUDA 12.8), NVIDIA VFX 패키지를 자동으로 설치합니다.\n\n"
            "• 앱을 새 버전으로 업데이트해도 설치된 VSR 환경은 그대로 유지됩니다.\n"
            "• 필요 없을 때는 설정에서 버튼 한 번으로 깔끔하게 삭제할 수 있습니다."
        )

        self.start_btn = QPushButton("설치 시작")
        self.start_btn.setProperty("primary", True)
        self.start_btn.clicked.connect(self._start)

        self.close_btn = QPushButton("닫기")
        self.close_btn.clicked.connect(self.reject)

        btns = QHBoxLayout()
        btns.addStretch()
        btns.addWidget(self.start_btn)
        btns.addWidget(self.close_btn)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)
        lay.addLayout(head_row)
        lay.addWidget(self.progress)
        lay.addWidget(self.log_view, 1)
        lay.addLayout(btns)

    def _start(self):
        self.start_btn.setEnabled(False)
        self.close_btn.setText("취소")
        self.log_view.clear()
        self.progress.setRange(0, 0)
        self.progress.show()

        self._worker = VsrInstallWorker()
        self._worker.step.connect(self._on_step)
        self._worker.log.connect(self._on_log)
        self._worker.finished.connect(self._on_finished)
        self._worker.start()

    def _on_step(self, text: str, pct: int):
        self.status.setText(text)
        if pct < 0:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(pct)

    def _on_log(self, line: str):
        self.log_view.appendPlainText(line)

    def _on_finished(self, ok: bool, msg: str):
        self._worker = None
        self.close_btn.setText("닫기")
        self.status.setText(msg)
        if ok:
            self._done_ok = True
            self.progress.setRange(0, 100)
            self.progress.setValue(100)
            self.start_btn.hide()
            self.installed.emit()
        else:
            self.progress.hide()
            self.start_btn.setText("다시 시도")
            self.start_btn.setEnabled(True)

    def done(self, r):
        if self._worker is not None:
            for name in ("step", "log", "finished"):
                try:
                    getattr(self._worker, name).disconnect()
                except RuntimeError:
                    pass
        super().done(r)

    def reject(self):
        if self._worker is not None:
            ans = QMessageBox.question(self, "설치 취소", "진행 중인 RTX VSR 설치를 중단할까요?")
            if ans == QMessageBox.StandardButton.Yes:
                self._worker.cancel()
                self.close_btn.setEnabled(False)
                self.status.setText("설치 중단 중…")
            return
        super().reject()
