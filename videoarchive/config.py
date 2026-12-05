"""Settings, read from environment variables or a `.env` file in the project folder.

See `.env.example` for every option with an explanation.
"""
import os
import re
from dataclasses import dataclass, field

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_dotenv(path):
    """Minimal .env reader: KEY=value lines, # comments, optional quotes.
    Real environment variables win over the file."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:   # -sig: Notepad's BOM
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key, value)


def _paths(value):
    # Folders separated by ";" (works on Windows too, where ":" is in drive letters)
    return [os.path.abspath(os.path.expanduser(p.strip())) for p in (value or "").split(";") if p.strip()]


@dataclass
class Config:
    data_dir: str
    library_dir: str
    scan_dirs: list = field(default_factory=list)
    host: str = "127.0.0.1"
    port: int = 8000
    user: str = ""
    password: str = ""
    secret_key: str = ""
    whisper_model: str = "small"
    whisper_device: str = "auto"
    language: str = ""
    transcribe: bool = True
    codename_regex: str = ""

    @property
    def db_path(self):
        return os.path.join(self.data_dir, "archive.db")

    @property
    def thumbs_dir(self):
        return os.path.join(self.data_dir, "thumbs")

    @property
    def uploads_tmp(self):
        return os.path.join(self.data_dir, "uploads")

    @property
    def roots(self):
        """Every folder videos may be indexed from (and therefore streamed from)."""
        seen, out = set(), []
        for p in [self.library_dir, *self.scan_dirs]:
            if p not in seen:
                seen.add(p)
                out.append(p)
        return out

    def is_allowed_path(self, path):
        path = os.path.realpath(path)
        for root in self.roots:
            root = os.path.realpath(root)
            if path == root or path.startswith(root.rstrip(os.sep) + os.sep):
                return True
        return False

    def ensure_dirs(self):
        for d in (self.data_dir, self.library_dir, self.thumbs_dir, self.uploads_tmp):
            os.makedirs(d, exist_ok=True)


def from_env(**overrides):
    load_dotenv(os.path.join(PROJECT_DIR, ".env"))
    env = os.environ.get
    data_dir = os.path.abspath(os.path.expanduser(env("VA_DATA_DIR") or os.path.join(PROJECT_DIR, "data")))
    cfg = Config(
        data_dir=data_dir,
        library_dir=os.path.abspath(os.path.expanduser(env("VA_LIBRARY_DIR") or os.path.join(PROJECT_DIR, "library"))),
        scan_dirs=_paths(env("VA_SCAN_DIRS")),
        host=env("VA_HOST", "127.0.0.1"),
        port=int(env("VA_PORT", "8000")),
        user=env("VA_USER", ""),
        password=env("VA_PASSWORD", ""),
        secret_key=env("VA_SECRET_KEY", ""),
        whisper_model=env("VA_WHISPER_MODEL", "small"),
        whisper_device=env("VA_WHISPER_DEVICE", "auto"),
        language=env("VA_LANGUAGE", ""),
        transcribe=env("VA_TRANSCRIBE", "1").strip().lower() not in ("0", "false", "no", "off"),
        codename_regex=env("VA_CODENAME_REGEX", ""),
    )
    for k, v in overrides.items():
        setattr(cfg, k, v)
    if cfg.codename_regex:
        re.compile(cfg.codename_regex)  # fail early on a typo
    # Keep downloaded Whisper models with the rest of the data.
    os.environ.setdefault("HF_HOME", os.path.join(cfg.data_dir, "models"))
    return cfg
