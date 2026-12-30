"""Local paths and config for the optional neural-network locator.

Works both from the repo checkout and from the standalone frozen exe: in the
latter case all optional NN files live next to the executable (models/,
nn_config.json, .nn-venv/, .nn-sidecar/). Nothing here imports torch.
"""
import json
import os
import sys
from pathlib import Path

CONFIG_NAME = "nn_config.json"
DEFAULT_MODEL_REL = os.path.join("models", "dm_corners.pth")
DEFAULT_SIDECAR_REL = os.path.join(".nn-sidecar", "nn_sidecar.py")


def base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def config_path():
    return base_dir() / CONFIG_NAME


def sidecar_script_path():
    return base_dir() / DEFAULT_SIDECAR_REL


def default_venv_python():
    base = base_dir() / ".nn-venv"
    if os.name == "nt":
        return base / "Scripts" / "python.exe"
    return base / "bin" / "python"


def _resolve(value):
    p = Path(str(value)).expanduser()
    if not p.is_absolute():
        p = base_dir() / p
    return p


def load_config():
    path = config_path()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(data):
    path = config_path()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def model_path(cfg=None):
    cfg = cfg if cfg is not None else load_config()
    raw = cfg.get("model") or DEFAULT_MODEL_REL
    return _resolve(raw)


def python_path(cfg=None):
    cfg = cfg if cfg is not None else load_config()
    raw = cfg.get("python")
    if raw:
        return _resolve(raw)
    return default_venv_python()


def relative_to_base(path):
    try:
        return os.path.relpath(str(path), str(base_dir()))
    except ValueError:
        return str(path)
