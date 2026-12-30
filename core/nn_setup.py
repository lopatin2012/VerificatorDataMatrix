"""One-command local setup of the optional neural-network locator.

Source checkout: installs torch/torchvision into the current venv.
Standalone release exe (frozen): creates a local ``.nn-venv`` next to the
exe, downloads the model from the GitHub release assets when missing, and
writes ``nn_config.json``; the exe then runs inference through the sidecar
Python process while keeping the main exe lightweight and torch-free.
"""
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

from . import nn_config, nn_locator

CPU_INDEX = "https://download.pytorch.org/whl/cpu"
CUDA_INDEX_TEMPLATE = "https://download.pytorch.org/whl/{tag}"
MODEL_URL = ("https://github.com/lopatin2012/VerificatorDataMatrix/"
             "releases/latest/download/dm_corners.pth")
MIN_MODEL_BYTES = 1_000_000
MAX_CPU_PYTHON = (3, 13)


def install_plan(force_cpu=False, cuda_index="cu128"):
    hw = nn_locator.hardware_info()
    if force_cpu or not hw.get("has_nvidia"):
        return {
            "index_url": CPU_INDEX,
            "device": "cpu",
            "accelerator": "CPU",
            "gpu": hw.get("gpu", ""),
            "cuda_index": cuda_index,
        }
    tag = str(cuda_index or "cu128").strip()
    if tag.startswith("http://") or tag.startswith("https://"):
        index_url = tag
        label = tag.rstrip("/").rsplit("/", 1)[-1]
    else:
        index_url = CUDA_INDEX_TEMPLATE.format(tag=tag)
        label = tag
    gpu = hw.get("gpu", "")
    accel = gpu if gpu.lower().startswith("nvidia") else f"NVIDIA {gpu}".strip()
    return {
        "index_url": index_url,
        "device": "cuda",
        "accelerator": f"{accel} ({label})".strip(),
        "gpu": gpu,
        "cuda_index": tag,
    }


def _run(cmd, log):
    log("> " + " ".join(str(c) for c in cmd))
    try:
        return subprocess.run(cmd, check=False).returncode == 0
    except OSError as exc:
        log(f"Не удалось запустить: {exc}")
        return False


def find_system_python(log=print):
    """Find a real Python 3.9..3.13 interpreter for the release sidecar venv."""
    candidates = []
    env_py = os.environ.get("DM_PYTHON")
    if env_py:
        candidates.append([env_py])
    if os.name == "nt":
        py = shutil.which("py")
        if py:
            for ver in ("3.12", "3.11", "3.13", "3.10", "3.9"):
                candidates.append([py, "-" + ver])
        for name in ("python", "python3"):
            exe = shutil.which(name)
            if exe:
                candidates.append([exe])
    else:
        for name in ("python3", "python"):
            exe = shutil.which(name)
            if exe:
                candidates.append([exe])
    seen = set()
    for cmd in candidates:
        key = tuple(cmd)
        if key in seen:
            continue
        seen.add(key)
        try:
            res = subprocess.run(
                cmd + ["-c", "import sys; print(sys.version_info[0], "
                             "sys.version_info[1])"],
                capture_output=True, text=True, timeout=15)
        except Exception:
            continue
        if res.returncode != 0:
            continue
        try:
            parts = res.stdout.strip().split()
            ver = (int(parts[0]), int(parts[1]))
        except (ValueError, IndexError):
            continue
        if (3, 9) <= ver <= MAX_CPU_PYTHON:
            return cmd
        log(f"Пропущен Python {ver[0]}.{ver[1]}: нужен 3.9–3.13 для PyTorch.")
    return None


def download_model(dest, url=MODEL_URL, log=print):
    dest = Path(dest)
    if dest.is_file() and dest.stat().st_size >= MIN_MODEL_BYTES:
        log(f"Модель уже есть: {dest}")
        return True
    tmp = dest.with_suffix(dest.suffix + ".part")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        log(f"Не удалось создать папку для модели {dest.parent}: {exc}")
        return False
    log(f"Скачиваю модель: {url}")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "DataMatrixVerifier"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last_pct = -1
            with open(tmp, "wb") as f:
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if total:
                        pct = int(done * 100 / total)
                        if pct >= last_pct + 10:
                            last_pct = pct
                            log(f"  {pct}% ({done // 1024} КБ из {total // 1024} КБ)")
        if tmp.stat().st_size < MIN_MODEL_BYTES:
            tmp.unlink(missing_ok=True)
            log("Ошибка: скачанный файл модели слишком маленький.")
            return False
        tmp.replace(dest)
        log(f"Модель сохранена: {dest}")
        return True
    except Exception as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        log(f"Не удалось скачать модель: {exc}")
        log("Скачайте dm_corners.pth из GitHub Releases и положите в "
            f"{dest.parent}")
        return False


def _install_packages(python_cmd, plan, with_training, log):
    base = list(python_cmd)
    if not _run(base + ["-m", "pip", "install", "numpy", "pillow"], log):
        return False
    torch_cmd = base + ["-m", "pip", "install", "torch", "torchvision",
                        "--index-url", plan["index_url"]]
    if not _run(torch_cmd, log):
        log("Установка PyTorch не удалась. Проверьте интернет/драйвер GPU; "
            "для процессора используйте --nn-cpu.")
        return False
    if with_training:
        if not _run(base + ["-m", "pip", "install", "datasets"], log):
            return False
    return True


def _print_status(log):
    st = nn_locator.status()
    log("")
    log("Нейросетевой локатор:")
    log(f"  доступен: {'да' if st['available'] else 'нет'}")
    if st["available"]:
        mode = "в процессе" if st["mode"] == "inprocess" else "локальный sidecar"
        log(f"  режим: {mode}, устройство: {st['device'] or '—'}"
            f", torch {st['torch_version'] or '—'}")
    elif st.get("reason"):
        log(f"  причина: {st['reason']}")
    if st.get("gpu"):
        log(f"  GPU: {st['gpu']}")
    log(f"  модель: {st['model_path']} "
        f"({'есть' if st['model_exists'] else 'нет'})")
    if getattr(sys, "frozen", False):
        log(f"  локальная среда: {st['python_path']} "
            f"({'есть' if st['python_exists'] else 'нет'})")
    return st


def run_setup(force_cpu=False, cuda_index="cu128", with_training=False,
              dry_run=False, log=print):
    plan = install_plan(force_cpu=force_cpu, cuda_index=cuda_index)
    log("Настройка нейросетевого локатора DataMatrix")
    log(f"  ускоритель: {plan['accelerator']}")
    log(f"  индекс PyTorch: {plan['index_url']}")
    frozen = getattr(sys, "frozen", False)
    log(f"  режим: {'релизный exe (sidecar .nn-venv)' if frozen else 'исходники (.venv)'}")

    if dry_run:
        if frozen:
            py_cmd = find_system_python(log=log)
            log("  будет создана .nn-venv рядом с exe, установлены numpy, "
                "pillow, torch, torchvision")
            log(f"  модель: {nn_config.model_path()}")
            log("  системный Python: " +
                (" ".join(py_cmd) if py_cmd else "не найден (нужен 3.9–3.13)"))
        else:
            log("  будет установлено в текущий venv: numpy, pillow, torch, "
                "torchvision")
        log("  (dry-run: ничего не изменено)")
        return 0

    if frozen:
        base = nn_config.base_dir()
        dest_model = nn_config.model_path()
        if not download_model(dest_model, log=log):
            return 1
        py_cmd = find_system_python(log=log)
        if py_cmd is None:
            log("Не найден Python 3.9–3.13. Установите Python с python.org "
                "(галочка Add to PATH) или задайте DM_PYTHON=путь\\python.exe "
                "и повторите --nn-setup.")
            return 1
        log("Системный Python: " + " ".join(py_cmd))
        venv_dir = base / ".nn-venv"
        venv_py = nn_config.default_venv_python()
        if not venv_py.is_file():
            if not _run(py_cmd + ["-m", "venv", str(venv_dir)], log):
                log("Не удалось создать локальную среду .nn-venv.")
                return 1
        if not _install_packages([str(venv_py)], plan, with_training, log):
            return 1
        try:
            nn_locator.ensure_sidecar_script()
        except OSError as exc:
            log(f"Не удалось записать sidecar-скрипт: {exc}")
            return 1
        cfg = nn_config.load_config()
        cfg.update({
            "enabled": True,
            "python": nn_config.relative_to_base(venv_py),
            "model": nn_config.relative_to_base(dest_model),
            "device": "cpu" if force_cpu else "auto",
            "cuda_index": plan["cuda_index"],
        })
        try:
            nn_config.save_config(cfg)
        except OSError as exc:
            log(f"Не удалось записать nn_config.json: {exc}")
            return 1
        log(f"Конфигурация сохранена: {nn_config.config_path()}")
        nn_locator.reset_cache()
        _print_status(log)
        log("Готово. Перезапустите DataMatrixVerifier.exe.")
        return 0

    # Source checkout: torch is installed into the active venv, no sidecar.
    python = [sys.executable]
    if not _install_packages(python, plan, with_training, log):
        return 1
    cfg = nn_config.load_config()
    dest_model = nn_config.model_path(cfg)
    if not download_model(dest_model, log=log):
        return 1
    cfg["enabled"] = True
    cfg["model"] = nn_config.relative_to_base(dest_model)
    cfg["device"] = "cpu" if force_cpu else cfg.get("device", "auto")
    try:
        nn_config.save_config(cfg)
    except OSError as exc:
        log(f"Не удалось записать nn_config.json: {exc}")
        return 1
    nn_locator.reset_cache()
    _print_status(log)
    log("Готово. Нейросетевой локатор включён в текущем venv.")
    return 0


def status_text():
    st = nn_locator.status()
    lines = [
        "Нейросетевой локатор: " +
        ("доступен" if st["available"] else "недоступен"),
    ]
    if st["available"]:
        lines.append(f"Режим: {st['mode']}, устройство: {st['device'] or '—'}, "
                     f"torch: {st['torch_version'] or '—'}")
    elif st.get("reason"):
        lines.append(f"Причина: {st['reason']}")
    if st.get("gpu"):
        lines.append(f"GPU: {st['gpu']}")
    lines.append(f"Модель: {st['model_path']} "
                 f"({'есть' if st['model_exists'] else 'нет'})")
    lines.append(f"Настройка: {st['setup_command']}")
    return "\n".join(lines)
