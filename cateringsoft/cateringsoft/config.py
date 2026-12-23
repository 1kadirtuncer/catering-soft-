"""Uygulama ayarları ve dosya yolları."""
from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path

APP_NAME = "CateringSoft"


def project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def default_home() -> Path:
    env = os.environ.get("CATERINGSOFT_HOME")
    if env:
        return Path(env)
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("APPDATA", str(Path.home())))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share")))
    return base / APP_NAME


def static_dir() -> Path:
    """PyInstaller paketinde sys._MEIPASS, normalde paket klasörü."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", ".")) / "cateringsoft" / "static"
    return Path(__file__).resolve().parent / "static"


@dataclass
class Settings:
    home: Path = field(default_factory=default_home)
    host: str = "127.0.0.1"
    port: int = 8765

    # parola özeti (scrypt) - OWASP: n>=2**15 önerilir
    scrypt_n: int = 2 ** 15
    scrypt_r: int = 8
    scrypt_p: int = 1

    # brute-force kilitleme
    max_failed_logins: int = 5
    lock_seconds: int = 900          # 1. kilit 15 dk, sonraki kilitler 2x, 4x ...
    max_lock_seconds: int = 24 * 3600

    # IP tabanlı hız sınırı (pencere saniye)
    login_limit: int = 10
    login_window: int = 60
    api_limit: int = 600
    api_window: int = 60

    # oturum
    session_idle: int = 1800
    session_absolute: int = 8 * 3600
    secure_cookies: bool = False     # HTTPS arkasında True yapın
    trust_proxy: bool = False        # True ise X-Forwarded-For kullanılır

    integrity_interval: int = 30     # saniye, arka plan bütünlük denetimi
    max_body: int = 1_000_000

    # geliştirici modu (yalnızca localhost / 127.0.0.1 / ::1 isteklerinde geçerlidir)
    dev_mode: bool = False
    dev_tenant: str = "alfa"

    def __post_init__(self):
        self.home = Path(self.home)

    @property
    def master_path(self) -> Path:
        return self.home / "master.db"

    @property
    def tenants_dir(self) -> Path:
        return self.home / "tenants"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    def ensure_dirs(self) -> None:
        for p in (self.home, self.tenants_dir, self.logs_dir):
            p.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.home, 0o700)
        except OSError:
            pass

    @classmethod
    def from_config(cls, config_path: str | Path | None = None, home: str | Path | None = None) -> "Settings":
        """JSON ayar dosyasını (config/settings.json) ve ortam değişkenlerini yükler."""
        root = project_root()
        cfg_file: Path | None = None
        env_cfg = os.environ.get("CATERINGSOFT_CONFIG")
        if config_path:
            cfg_file = Path(config_path)
        elif env_cfg:
            cfg_file = Path(env_cfg)
        else:
            candidate = root / "config" / "settings.json"
            if candidate.is_file():
                cfg_file = candidate

        valid_keys = {f.name for f in fields(cls)}
        kw: dict = {}
        if cfg_file and cfg_file.is_file():
            raw = json.loads(cfg_file.read_text(encoding="utf-8"))
            for k, v in raw.items():
                if k.startswith("_") or k not in valid_keys:
                    continue
                if k == "home" and v:
                    p = Path(v)
                    kw["home"] = (root / p).resolve() if not p.is_absolute() else p
                else:
                    kw[k] = v

        # Ortam değişkeni geçersiz kılmaları (override)
        if os.environ.get("CATERINGSOFT_HOME"):
            kw["home"] = Path(os.environ["CATERINGSOFT_HOME"])
        if os.environ.get("CATERINGSOFT_HOST"):
            kw["host"] = os.environ["CATERINGSOFT_HOST"]
        if os.environ.get("CATERINGSOFT_PORT"):
            kw["port"] = int(os.environ["CATERINGSOFT_PORT"])
        if os.environ.get("CATERINGSOFT_SECURE_COOKIES"):
            kw["secure_cookies"] = os.environ["CATERINGSOFT_SECURE_COOKIES"].lower() in ("1", "true", "yes")
        if os.environ.get("CATERINGSOFT_DEV_MODE"):
            kw["dev_mode"] = os.environ["CATERINGSOFT_DEV_MODE"].lower() in ("1", "true", "yes", "on")
        if os.environ.get("CATERINGSOFT_DEV_TENANT"):
            kw["dev_tenant"] = os.environ["CATERINGSOFT_DEV_TENANT"].strip().lower()

        if home:
            kw["home"] = Path(home)
        return cls(**kw)
