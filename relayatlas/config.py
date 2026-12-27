import json
import os
import socket
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import APP_NAME


def env(name: str, default: str = "") -> str:
    val = os.getenv(f"MINDMESH_{name}")
    if val is not None:
        return val
    legacy = os.getenv(f"RELAYATLAS_{name}")
    if legacy is not None:
        return legacy
    return default


def _safe_home() -> Path:
    try:
        return Path.home()
    except RuntimeError:
        return Path(tempfile.gettempdir())


def _user_data_dir() -> Path:
    if os.name == "nt":
        local = os.getenv("LOCALAPPDATA", "").strip()
        if local:
            return Path(local) / "MindMesh"
        return _safe_home() / ".mindmesh"
    if sys.platform == "darwin":
        return _safe_home() / "Library" / "Application Support" / "MindMesh"
    xdg = os.getenv("XDG_DATA_HOME", "").strip()
    if xdg:
        return Path(xdg) / "mindmesh"
    return _safe_home() / ".local" / "share" / "mindmesh"


def default_data_dir() -> Path:
    override = env("DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    root = Path(__file__).resolve().parents[1]
    if (root / "pyproject.toml").is_file():
        return root / "data"
    return _user_data_dir()


def load_saved_settings(data_dir: Path) -> dict[str, str]:
    path = Path(data_dir) / "settings.json"
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {k: str(v or "").strip() for k, v in raw.items() if k in ("llm_base_url", "llm_api_key", "llm_model")}
    except (OSError, ValueError):
        pass
    return {}


def save_settings(data_dir: Path, *, llm_base_url: str, llm_api_key: str, llm_model: str) -> Path:
    d = Path(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    path = d / "settings.json"
    tmp = d / "settings.json.tmp"
    payload = {
        "llm_base_url": llm_base_url.strip(),
        "llm_api_key": llm_api_key.strip(),
        "llm_model": llm_model.strip(),
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


@dataclass
class AppConfig:
    app_name: str = field(default_factory=lambda: env("APP_NAME", APP_NAME))
    data_dir: Path = field(default_factory=default_data_dir)
    host: str = field(default_factory=lambda: env("HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(env("PORT", "18790")))
    llm_base_url: str = field(default_factory=lambda: env("LLM_BASE_URL"))
    llm_api_key: str = field(default_factory=lambda: env("LLM_API_KEY"), repr=False)
    llm_model: str = field(default_factory=lambda: env("LLM_MODEL"))
    probe_token: str = field(default_factory=lambda: env("PROBE_TOKEN"), repr=False)
    ui_token: str = field(default_factory=lambda: env("UI_TOKEN"), repr=False)
    node_id: str = field(default_factory=lambda: env("NODE_ID", socket.gethostname()))
    demo_mode: bool = False

    def __post_init__(self) -> None:
        if not 1 <= self.port <= 65535:
            raise ValueError("MINDMESH_PORT / RELAYATLAS_PORT must be between 1 and 65535")
        if self.demo_mode:
            return
        saved = load_saved_settings(self.data_dir)
        if not self.llm_base_url and saved.get("llm_base_url"):
            self.llm_base_url = saved["llm_base_url"]
        if not self.llm_api_key and saved.get("llm_api_key"):
            self.llm_api_key = saved["llm_api_key"]
        if not self.llm_model and saved.get("llm_model"):
            self.llm_model = saved["llm_model"]
