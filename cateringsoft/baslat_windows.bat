@echo off
cd /d "%~dp0"
echo === CateringSoft Baslatiliyor (Veritabani: .\data ^| Ayarlar: .\config\settings.json) ===
python -m cateringsoft verify
echo Web arayuzu: http://127.0.0.1:8765
python -m cateringsoft serve
pause
