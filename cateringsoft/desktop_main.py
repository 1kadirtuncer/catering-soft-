"""PyInstaller giriş noktası (tek tıkla çalışan masaüstü paketi)."""
import sys

from cateringsoft.desktop import main

if __name__ == "__main__":
    sys.exit(main())
