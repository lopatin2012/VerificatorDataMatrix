"""Neural-network DataMatrix locator (corner regression).

Trained on shortery/dm-codes (ResNet18 + 4-corner head). Used as a fallback
locator when zxing and the classic L-pattern detection find nothing.

Torch is optional and imported lazily. In the standalone release exe torch is
not bundled, so a local `.nn-venv` can be prepared next to the exe by
``DataMatrixVerifier.exe --nn-setup``; in that case inference runs in a
sidecar Python process using the same model file.
"""
import json
import os
import subprocess
import sys

import cv2
import numpy as np
from PIL import Image

from . import nn_config

INPUT_SIZE = 512

SIDECAR_SOURCE = r'''"""Sidecar inference for the optional DataMatrix corner locator."""
import json
import sys

from PIL import Image
import torch
import torch.nn as nn
import torchvision
from torchvision import transforms as T


def _load_ckpt(path):
    try:
        return torch.load(path, map_location="cpu", weights_only=True)
    except TypeError:
        return torch.load(path, map_location="cpu")
    except Exception:
        return torch.load(path, map_location="cpu", weights_only=False)


def main():
    if len(sys.argv) < 5:
        sys.exit("usage: nn_sidecar.py model device width height")
    model_path, want_device = sys.argv[1], sys.argv[2]
    w, h = int(sys.argv[3]), int(sys.argv[4])
    raw = sys.stdin.buffer.read()
    img = Image.frombytes("RGB", (w, h), raw)
    ck = _load_ckpt(model_path)
    input_size = int(ck.get("input_size", 512))
    model = torchvision.models.resnet18()
    model.fc = nn.Linear(model.fc.in_features, 8)
    model.load_state_dict(ck["state_dict"])
    model.eval()
    device = "cpu"
    if want_device != "cpu" and torch.cuda.is_available():
        device = "cuda"
    model.to(device)
    img = img.resize((input_size, input_size), Image.LANCZOS)
    x = T.functional.to_tensor(img).unsqueeze(0).to(device)
    with torch.no_grad():
        out = model(x).cpu().numpy().reshape(-1).clip(0, 1)
    print(json.dumps([float(v) for v in out]))


if __name__ == "__main__":
    main()
'''

_cache = {"key": None, "state": None}
_gpu_cache = {"done": False, "name": ""}


def _gpu_name():
    if _gpu_cache["done"]:
        return _gpu_cache["name"]
    _gpu_cache["done"] = True
    try:
        res = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            capture_output=True, text=True, timeout=4)
        if res.returncode == 0 and res.stdout.strip():
            _gpu_cache["name"] = res.stdout.strip().splitlines()[0].strip()
    except Exception:
        pass
    return _gpu_cache["name"]


def hardware_info():
    gpu = _gpu_name()
    return {"gpu": gpu, "has_nvidia": bool(gpu)}


def setup_command():
    if getattr(sys, "frozen", False):
        name = os.path.basename(sys.executable)
        return f'"{name}" --nn-setup'
    if os.name == "nt":
        return r".venv\Scripts\python.exe main.py --nn-setup"
    return ".venv/bin/python main.py --nn-setup"


def reset_cache():
    _cache["key"] = None
    _cache["state"] = None


def _state_key(cfg, model):
    def mtime(path):
        try:
            return os.stat(str(path)).st_mtime_ns
        except OSError:
            return 0
    return (
        mtime(nn_config.config_path()),
        mtime(model),
        str(nn_config.python_path(cfg)),
        mtime(nn_config.sidecar_script_path()),
        bool(getattr(sys, "frozen", False)),
    )


def _try_inprocess():
    try:
        import torch
        import torchvision
        return torch, torchvision, ""
    except Exception as exc:
        return None, None, str(exc)


def _load_ckpt(torch, path):
    try:
        return torch.load(path, map_location="cpu", weights_only=True)
    except TypeError:
        return torch.load(path, map_location="cpu")
    except Exception:
        return torch.load(path, map_location="cpu", weights_only=False)


def _want_device(torch, cfg):
    want = str(cfg.get("device") or "auto").lower()
    if want == "cpu":
        return "cpu"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def ensure_sidecar_script():
    path = nn_config.sidecar_script_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_text(encoding="utf-8") != SIDECAR_SOURCE:
        path.write_text(SIDECAR_SOURCE, encoding="utf-8", newline="\n")
    return path


def _probe_sidecar(python):
    try:
        res = subprocess.run(
            [str(python), "-c",
             "import torch, torchvision; print(torch.__version__, "
             "torch.cuda.is_available())"],
            capture_output=True, text=True, timeout=60)
        if res.returncode == 0:
            parts = res.stdout.strip().split()
            return parts[0] if parts else ""
        return None
    except Exception:
        return None


def _init_state(force=False):
    cfg = nn_config.load_config()
    model = nn_config.model_path(cfg)
    key = _state_key(cfg, model)
    if not force and _cache["key"] == key and _cache["state"] is not None:
        return _cache["state"]
    _cache["key"] = key
    state = {
        "available": False,
        "mode": None,
        "reason": "",
        "device": "",
        "model": str(model),
        "torch_version": "",
    }
    if cfg.get("enabled", True) is False:
        state["reason"] = "отключён в nn_config.json"
        _cache["state"] = state
        return state
    if not model.is_file():
        state["reason"] = f"модель не найдена: {model}"
        _cache["state"] = state
        return state
    torch, torchvision, imp_err = _try_inprocess()
    if torch is not None:
        try:
            ck = _load_ckpt(torch, str(model))
            input_size = int(ck.get("input_size", INPUT_SIZE))
            m = torchvision.models.resnet18()
            m.fc = torch.nn.Linear(m.fc.in_features, 8)
            m.load_state_dict(ck["state_dict"])
            m.eval()
            device = _want_device(torch, cfg)
            m.to(torch.device(device))
            state.update({
                "available": True,
                "mode": "inprocess",
                "device": device,
                "torch_version": getattr(torch, "__version__", ""),
                "input_size": input_size,
                "model_obj": m,
                "torch": torch,
            })
        except Exception as exc:
            state["reason"] = f"ошибка загрузки модели: {exc}"
        _cache["state"] = state
        return state

    python = nn_config.python_path(cfg)
    if not python.is_file():
        state["reason"] = (
            "torch не установлен; локальная среда NN не найдена — "
            f"запустите {setup_command()}")
        _cache["state"] = state
        return state
    try:
        script = ensure_sidecar_script()
    except OSError as exc:
        state["reason"] = f"не удалось создать sidecar-скрипт: {exc}"
        _cache["state"] = state
        return state
    torch_ver = _probe_sidecar(python)
    if torch_ver is None:
        state["reason"] = (
            "torch не импортируется в локальной среде NN — "
            f"перезапустите {setup_command()}")
        _cache["state"] = state
        return state
    want = str(cfg.get("device") or "auto").lower()
    device = "cpu" if want == "cpu" else ("auto" if want == "auto" else want)
    state.update({
        "available": True,
        "mode": "sidecar",
        "device": device,
        "torch_version": torch_ver,
        "python": str(python),
        "script": str(script),
    })
    _cache["state"] = state
    return state


def available():
    return bool(_init_state().get("available"))


def unavailable_reason():
    return _init_state().get("reason", "")


def status():
    cfg = nn_config.load_config()
    state = _init_state(force=True)
    python = nn_config.python_path(cfg)
    model = nn_config.model_path(cfg)
    hw = hardware_info()
    return {
        "available": bool(state.get("available")),
        "mode": state.get("mode"),
        "reason": state.get("reason", ""),
        "device": state.get("device", ""),
        "model_path": str(model),
        "model_exists": model.is_file(),
        "config_path": str(nn_config.config_path()),
        "config_exists": nn_config.config_path().is_file(),
        "python_path": str(python),
        "python_exists": python.is_file(),
        "enabled": cfg.get("enabled", True) is not False,
        "gpu": hw.get("gpu", ""),
        "has_nvidia": hw.get("has_nvidia", False),
        "torch_version": state.get("torch_version", ""),
        "setup_command": setup_command(),
    }


def _image_to_rgb(img):
    if not isinstance(img, np.ndarray):
        return np.asarray(img.convert("RGB"), dtype=np.uint8)
    if img.ndim == 2:
        return cv2.cvtColor(img, cv2.COLOR_GRAY2RGB)
    if img.shape[2] == 4:
        return cv2.cvtColor(img, cv2.COLOR_BGRA2RGB)
    return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)


def predict(img):
    """Predict the 4 DataMatrix corners.

    `img`: PIL image (RGB) or BGR numpy array. Returns a 4x2 float array in
    (x, y) image coordinates, or None if the model is unavailable.
    """
    state = _init_state()
    if not state.get("available"):
        return None
    try:
        rgb = _image_to_rgb(img)
        h, w = rgb.shape[:2]
        if state.get("mode") == "inprocess":
            out = _forward_inprocess(rgb, state)
        else:
            raw = np.ascontiguousarray(rgb, dtype=np.uint8).tobytes()
            cmd = [
                state["python"], state["script"], state["model"],
                state["device"], str(w), str(h),
            ]
            res = subprocess.run(cmd, input=raw, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, timeout=90)
            if res.returncode != 0:
                return None
            vals = json.loads(res.stdout.decode("utf-8"))
            out = np.asarray(vals, dtype=np.float32).reshape(4, 2)
        out = out.clip(0, 1)
        return out * np.array([w, h], dtype=np.float32)
    except Exception:
        return None


def _forward_inprocess(rgb, state):
    torch = state["torch"]
    model = state["model_obj"]
    device = state["device"]
    size = int(state.get("input_size", INPUT_SIZE))
    pil = Image.fromarray(rgb).resize((size, size), Image.LANCZOS)
    x = torch.from_numpy(np.asarray(pil, dtype=np.float32) / 255.0)
    x = x.permute(2, 0, 1).unsqueeze(0).to(device)
    with torch.no_grad():
        out = model(x).cpu().numpy().reshape(4, 2)
    return out


def predict_quad(img):
    """Return corners as a 4x2 array ordered for extract_grid."""
    pts = predict(img)
    if pts is None:
        return None
    return np.asarray(pts, dtype=np.float32).reshape(4, 2)
