#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
echo "=== CateringSoft Başlatılıyor (Veritabanı: ./data | Ayarlar: ./config/settings.json) ==="
python3 -m cateringsoft verify
echo "Web arayüzü: http://127.0.0.1:8765"
python3 -m cateringsoft serve
