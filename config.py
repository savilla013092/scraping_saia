import os


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(dotenv_path):
    if not os.path.exists(dotenv_path):
        return
    with open(dotenv_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip().lstrip("\ufeff")
            value = value.strip().strip("'").strip('"')
            if key and key not in os.environ:
                os.environ[key] = value


def _env_bool(name, default=False):
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name, default):
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _env_years(name, default):
    raw = os.getenv(name, "").strip()
    if not raw:
        return list(default)
    years = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    return years or list(default)


_load_dotenv(os.path.join(BASE_DIR, ".env"))

# SAIA
BASE_URL = os.getenv("SAIA_BASE_URL", "https://saia-serviciudad.netsaia.com/").strip()
USERNAME = (os.getenv("SAIA_USERNAME") or os.getenv("SAIA_USER") or "").strip()
PASSWORD = (os.getenv("SAIA_PASSWORD") or "").strip()

# Paths
DOWNLOAD_DIR = os.getenv("DOWNLOAD_DIR", os.path.join(BASE_DIR, "Descargas"))
LOG_FILE = os.getenv("LOG_FILE", os.path.join(BASE_DIR, "log_descargas.csv"))

# Browser/runtime
HEADLESS = _env_bool("HEADLESS", default=False)
TIMEOUT = _env_int("TIMEOUT", default=30)
RETRY_COUNT = _env_int("RETRY_COUNT", default=3)

# Years to process
YEARS_TO_PROCESS = _env_years("YEARS_TO_PROCESS", default=["2025", "2026"])

# Fast mode for phase 1 page extraction (None = no limit)
MAX_PAGES_TO_EXTRACT = _env_int("MAX_PAGES_TO_EXTRACT", default=80)
if MAX_PAGES_TO_EXTRACT <= 0:
    MAX_PAGES_TO_EXTRACT = None


def ensure_credentials():
    if USERNAME and PASSWORD:
        return
    raise RuntimeError(
        "Credenciales faltantes. Defina SAIA_USERNAME y SAIA_PASSWORD en .env "
        "o como variables de entorno."
    )


os.makedirs(DOWNLOAD_DIR, exist_ok=True)
for year in YEARS_TO_PROCESS:
    os.makedirs(os.path.join(DOWNLOAD_DIR, year), exist_ok=True)
