"""Masaüstü paketi üretir:  python build_desktop.py

Önce:  pip install pyinstaller
Çıktı: dist/CateringSoft (Windows: CateringSoft.exe tek dosya, macOS: CateringSoft.app)
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    try:
        import PyInstaller.__main__ as pyi
    except ImportError:
        print("PyInstaller yok. Kurun:  python -m pip install pyinstaller", file=sys.stderr)
        return 1
    # Paketlemeden önce testler geçmeli
    if subprocess.call([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-q"], cwd=HERE) != 0:
        print("Testler başarısız, paketleme iptal.", file=sys.stderr)
        return 2
    # PyInstaller önbelleğini proje içinde tut (yazma izni sorunlarını önler)
    os.environ.setdefault("PYINSTALLER_CONFIG_DIR", os.path.join(HERE, "build", ".pyi-cache"))
    sep = ";" if sys.platform.startswith("win") else ":"
    args = [
        os.path.join(HERE, "desktop_main.py"),
        "--name", "CateringSoft",
        "--noconfirm", "--clean", "--windowed",
        "--add-data", f"{os.path.join(HERE, 'cateringsoft', 'static')}{sep}cateringsoft/static",
        "--distpath", os.path.join(HERE, "dist"),
        "--workpath", os.path.join(HERE, "build"),
        "--specpath", os.path.join(HERE, "build"),
    ]
    # macOS'ta .app paketi (onedir), diğerlerinde tek dosya
    args.append("--onedir" if sys.platform == "darwin" else "--onefile")
    pyi.run(args)
    print("\nHazır:", os.path.join(HERE, "dist"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
