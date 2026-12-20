# PyInstaller 빌드 설정:  pyinstaller MangaViewer.spec
# 배포용 exe 는 용량 때문에 PyTorch/VSR 을 넣지 않는다 (Lanczos 업스케일로 동작).
# VSR 을 쓰려면 README 의 '소스로 실행' 방법을 사용.
a = Analysis(
    ["main.py"],
    datas=[("mangaviewer/assets", "mangaviewer/assets")],
    excludes=["torch", "nvvfx", "tkinter", "matplotlib", "scipy", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="MangaViewer",
          icon="mangaviewer/assets/icon.ico", console=False, upx=False)
coll = COLLECT(exe, a.binaries, a.datas, upx=False, name="MangaViewer")
