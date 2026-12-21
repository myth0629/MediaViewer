"""업스케일 백엔드.

- VsrUpscaler : NVIDIA RTX Video Super Resolution (nvidia-vfx 패키지, Windows + RTX GPU)
- LanczosUpscaler : 어디서나 동작하는 대체 경로 (Pillow Lanczos + 약한 샤프닝)

VSR 은 '영상 프레임 1장'을 받는 API 라서, 만화 페이지 1장을 프레임 1장으로 넣으면 그대로 이미지 업스케일이 된다.
"""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
import struct
import subprocess
import sys

from PIL import Image, ImageFilter

LANCZOS = Image.Resampling.LANCZOS


def resize_hq(img: Image.Image, w: int, h: int) -> Image.Image:
    """축소/확대 공통 고품질 리사이즈. 스크린톤 모아레를 줄이려 축소는 reducing_gap 사용."""
    if (w, h) == img.size:
        return img
    if w < img.width:
        return img.resize((w, h), LANCZOS, reducing_gap=2.0)
    return img.resize((w, h), LANCZOS)


class LanczosUpscaler:
    name = "Lanczos"

    def upscale(self, img: Image.Image, w: int, h: int) -> Image.Image:
        out = img.resize((w, h), LANCZOS)
        if w >= img.width * 1.3:
            out = out.filter(ImageFilter.UnsharpMask(radius=1.2, percent=45, threshold=2))
        return out

    def close(self):
        pass


def _ceil8(v: int) -> int:
    return max(8, ((v + 7) // 8) * 8)


class VsrUpscaler:
    """RTX VSR. 만들기는 어느 스레드에서나 되지만, upscale/close 는 한 스레드에서만 호출할 것.

    CUDA 효과(effect)는 첫 upscale 때 그 스레드에서 만들어진다.
    """

    name = "RTX VSR"
    supports_enhance = True
    # 저해상도 스캔(예: 560x420)도 VSR 을 적용하고, 초장축 웹툰 등 VRAM 과부하만 방지.
    MIN_SIDE, MAX_LONG, MAX_SHORT = 32, 4608, 4096

    def __init__(self, quality: str = "", strength: float = 1.0):
        import torch  # noqa: F401  (없으면 ImportError → 대체 경로)
        import nvvfx

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA 를 사용할 수 없음 (CUDA 빌드 PyTorch 와 RTX GPU 필요)")
        self.torch = torch
        self.nvvfx = nvvfx
        self.qualities = [m for m in nvvfx.QualityLevel.__members__
                          if not m.startswith(("DENOISE_", "DEBLUR_"))]
        if not self.qualities:
            raise RuntimeError("사용 가능한 VSR 품질 모드가 없음")
        self.quality = quality if quality in self.qualities else self._default_quality()
        self.strength = float(strength)
        self.device_index = torch.cuda.current_device()
        self.gpu_name = torch.cuda.get_device_name(self.device_index)
        self._stack: ExitStack | None = None
        self._effect = None
        self._size: tuple[int, int] | None = None

    def _default_quality(self) -> str:
        q = self.qualities
        # 만화 스캔은 압축 손상이 적은 '깨끗한 원본'에 가까워 High Bitrate 계열을 우선
        for cand in q:
            if "BITRATE" in cand and cand.endswith("HIGH"):
                return cand
        for pref in ("HIGH", "ULTRA", "MEDIUM"):
            if pref in q:
                return pref
        return q[0]

    def supports(self, img: Image.Image) -> bool:
        long_side, short_side = max(img.size), min(img.size)
        return (short_side >= self.MIN_SIDE
                and long_side <= self.MAX_LONG
                and short_side <= self.MAX_SHORT)

    def _ensure(self, w: int, h: int):
        if self._size == (w, h) and self._effect is not None:
            return
        self._close_effect()
        stack = ExitStack()
        nv = self.nvvfx
        effect = stack.enter_context(nv.VideoSuperRes(
            quality=nv.QualityLevel[self.quality],
            strength=self.strength,
            device=self.device_index,
            image_encoding=nv.ImageEncoding.RGB8,
        ))
        effect.output_width = w
        effect.output_height = h
        effect.load()
        self._stack, self._effect, self._size = stack, effect, (w, h)

    def upscale(self, img: Image.Image, w: int, h: int) -> Image.Image:
        torch = self.torch
        # nvvfx 는 출력 >= 입력 이어야 하므로 8의 배수 올림으로 항상 입력 이상을 보장
        ow = _ceil8(max(w, img.width))
        oh = _ceil8(max(h, img.height))
        self._ensure(ow, oh)
        src_mode = img.mode
        import numpy as np
        arr = np.asarray(img.convert("RGB"))
        with torch.cuda.device(self.device_index):
            t = torch.from_numpy(arr).to("cuda", non_blocking=True)
            t = t.permute(2, 0, 1).float().div_(255.0).contiguous()   # CHW, [0,1]
            out = torch.from_dlpack(self._effect.run(t).image).clone()
            if out.dtype != torch.uint8:
                out = out.clamp_(0, 1).mul_(255.0).round_().to(torch.uint8)
            out = out.permute(1, 2, 0).contiguous().cpu().numpy()
        res = Image.fromarray(out[..., :3], "RGB")
        if res.size != (w, h):
            res = res.resize((w, h), LANCZOS)
        if src_mode == "L":   # 흑백 원고는 색 번짐 없이 흑백으로 되돌림
            res = res.convert("L")
        return res

    def _close_effect(self):
        if self._stack is not None:
            try:
                self._stack.close()
            except Exception:
                pass
        self._stack = self._effect = self._size = None

    def close(self):
        self._close_effect()


def _read_exact(stream, n: int) -> bytes | None:
    buf = bytearray()
    while len(buf) < n:
        chunk = stream.read(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


class RemoteVsrUpscaler:
    """전용 vsr_env 백그라운드 프로세스로 RTX VSR 실행 (PyInstaller exe 에서도 동작)."""

    name = "RTX VSR"
    supports_enhance = True
    MIN_SIDE, MAX_LONG, MAX_SHORT = 32, 4608, 4096

    def __init__(self, python_exe: str, helper_script: str, quality: str = "", strength: float = 1.0,
                 extra_env: dict[str, str] | None = None, on_spawn=None):
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        env = os.environ.copy()
        for k in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV", "__PYVENV_LAUNCHER__"):
            env.pop(k, None)
        env.update(extra_env or {})
        self._proc = subprocess.Popen(
            [python_exe, "-u", helper_script, quality or "", str(float(strength))],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            creationflags=flags,
        )
        if on_spawn is not None:   # 준비가 끝나기 전에도 밖에서 프로세스를 끝낼 수 있게 알려 준다
            on_spawn(self._proc)
        assert self._proc.stdout is not None and self._proc.stdin is not None
        line = self._proc.stdout.readline()
        if not line:
            self.close()
            raise RuntimeError("VSR 프로세스가 예기치 않게 종료되었습니다")
        try:
            info = json.loads(line.decode("utf-8"))
        except ValueError as e:
            self.close()
            raise RuntimeError(f"VSR 초기화 응답 오류: {e}") from e
        if not info.get("ok"):
            self.close()
            raise RuntimeError(info.get("error") or "VSR 초기화 실패")
        self.gpu_name: str = info["gpu"]
        self.quality: str = info["quality"]
        self.qualities: list[str] = list(info["qualities"])
        self.strength = float(strength)

    def supports(self, img: Image.Image) -> bool:
        long_side, short_side = max(img.size), min(img.size)
        return (short_side >= self.MIN_SIDE
                and long_side <= self.MAX_LONG
                and short_side <= self.MAX_SHORT)

    def upscale(self, img: Image.Image, w: int, h: int) -> Image.Image:
        if self._proc.poll() is not None:
            raise RuntimeError("VSR 프로세스가 종료되었습니다")
        assert self._proc.stdin is not None and self._proc.stdout is not None
        is_gray = 1 if img.mode == "L" else 0
        src = img if img.mode in ("L", "RGB") else img.convert("RGB")
        payload = src.tobytes()
        self._proc.stdin.write(struct.pack("<5I", src.width, src.height, w, h, is_gray))
        self._proc.stdin.write(payload)
        self._proc.stdin.flush()

        hdr = _read_exact(self._proc.stdout, 12)
        if not hdr:
            raise RuntimeError("VSR 응답을 읽지 못했습니다")
        ow, oh, och = struct.unpack("<3I", hdr)
        if ow == 0:
            err_b = _read_exact(self._proc.stdout, oh) if oh else b""
            raise RuntimeError((err_b or b"VSR error").decode("utf-8", "replace"))
        raw = _read_exact(self._proc.stdout, ow * oh * och)
        if raw is None:
            raise RuntimeError("VSR 이미지 데이터가 끊겼습니다")
        return Image.frombytes("L" if och == 1 else "RGB", (ow, oh), raw)

    def close(self):
        proc = getattr(self, "_proc", None)
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(struct.pack("<5I", 0, 0, 0, 0, 0))
                proc.stdin.flush()
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=1.5)
        except Exception:
            try:
                proc.terminate()
            except Exception:
                pass
        self._proc = None


def create_upscaler(backend: str, quality: str = "", strength: float = 1.0, on_spawn=None):
    """(업스케일러, 상태 메시지, VSR 품질 목록) 반환. VSR 은 준비에 몇 초가 걸린다.

    on_spawn: VSR 전용 프로세스를 띄운 직후 그 Popen 으로 부른다 (준비 중 취소용).
    """
    if backend in ("auto", "vsr"):
        # 1) 현재 파이썬 환경에 torch + nvvfx 가 직접 설치된 경우
        try:
            vsr = VsrUpscaler(quality, strength)
            return vsr, f"RTX VSR 사용 중 · {vsr.gpu_name} · {vsr.quality}", vsr.qualities
        except ImportError:
            pass
        except Exception as e:  # 드라이버, GPU 미지원 등
            reason = str(e) or e.__class__.__name__
            return LanczosUpscaler(), f"VSR 사용 불가({reason}) → Lanczos 로 대체", []

        # 2) 앱 내 자동 설치된 전용 vsr_env (%APPDATA%\MangaViewer\vsr_env) 사용
        from .vsr_runtime import (ensure_helper_script, fix_vsr_env_home, is_vsr_env_installed,
                                  vsr_launch)
        if is_vsr_env_installed():
            try:
                fix_vsr_env_home()  # 이미 설치된 환경도 junction 경로를 실제 경로로 바꿔 둔다
            except OSError:
                pass
            try:
                helper = ensure_helper_script()
                python_exe, extra_env = vsr_launch()
                vsr = RemoteVsrUpscaler(python_exe, str(helper), quality, strength, extra_env,
                                        on_spawn)
                return vsr, f"RTX VSR 사용 중 · {vsr.gpu_name} · {vsr.quality}", vsr.qualities
            except Exception as e:
                reason = str(e) or e.__class__.__name__
                return LanczosUpscaler(), f"VSR 사용 불가({reason}) → Lanczos 로 대체", []

        return LanczosUpscaler(), "RTX VSR 미설치 (설정 → 업스케일에서 설치 가능) → Lanczos 사용 중", []
    return LanczosUpscaler(), "Lanczos 업스케일 사용 중", []
