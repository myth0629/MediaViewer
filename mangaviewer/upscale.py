"""업스케일 백엔드.

- VsrUpscaler : NVIDIA RTX Video Super Resolution (nvidia-vfx 패키지, Windows + RTX GPU)
- LanczosUpscaler : 어디서나 동작하는 대체 경로 (Pillow Lanczos + 약한 샤프닝)

VSR 은 '영상 프레임 1장'을 받는 API 라서, 만화 페이지 1장을 프레임 1장으로 넣으면 그대로 이미지 업스케일이 된다.
"""
from __future__ import annotations

from contextlib import ExitStack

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


def _round8(v: int) -> int:
    return max(8, round(v / 8) * 8)


class VsrUpscaler:
    """RTX VSR. 반드시 생성한 스레드에서만 호출할 것 (CUDA 컨텍스트)."""

    name = "RTX VSR"
    # 모델 입력 해상도 제한 (가로 기준 640x360 ~ 3840x2160). 세로 원고는 축을 바꿔 판정.
    MIN_LONG, MIN_SIDE, MAX_LONG, MAX_SHORT = 640, 360, 3840, 2160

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
        return (self.MIN_LONG <= long_side <= self.MAX_LONG
                and self.MIN_SIDE <= short_side <= self.MAX_SHORT)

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
        ow, oh = _round8(w), _round8(h)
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


def create_upscaler(backend: str, quality: str = "", strength: float = 1.0):
    """(업스케일러, 상태 메시지, VSR 품질 목록) 반환."""
    if backend in ("auto", "vsr"):
        try:
            vsr = VsrUpscaler(quality, strength)
            return vsr, f"RTX VSR 사용 중 · {vsr.gpu_name} · {vsr.quality}", vsr.qualities
        except ImportError:
            reason = "nvidia-vfx / PyTorch 미설치"
        except Exception as e:  # 드라이버, GPU 미지원 등
            reason = str(e) or e.__class__.__name__
        return LanczosUpscaler(), f"VSR 사용 불가({reason}) → Lanczos 로 대체", []
    return LanczosUpscaler(), "Lanczos 업스케일 사용 중", []
