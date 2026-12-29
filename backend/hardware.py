"""
What this computer has: GPU, memory, processor and disk.

Nothing here starts a program, because the outbound firewall refuses that. So
the processor's name is read from the registry or /proc: platform.processor()
runs `uname` on Linux. A value that cannot be read is None, never a guess.
"""

from __future__ import annotations

import hashlib
import mmap
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

WINDOWS = sys.platform == "win32"
LINUX = sys.platform.startswith("linux")

DISPLAY_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
CPU_KEY = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
SYS_DRM = Path("/sys/class/drm")
CPUINFO = Path("/proc/cpuinfo")

VENDORS = {"10de": "nvidia", "1002": "amd", "8086": "intel"}  # PCI ids; virtual display adapters have others

# Cards with memory of their own. A name that matches none of these is treated as integrated: not knowing the
# size of a real card only picks smaller models, while calling shared RAM video memory picks ones that crawl.
_DISCRETE = {
    "amd": re.compile(r"\bRX ?\d{3}|\bR9 \d{3}|\bPro (W|VII)|Radeon VII|FirePro|Instinct|\bRX Vega (56|64)\b", re.I),
    "intel": re.compile(r"\bArc\b.*\b[AB]\d{2,3}M?\b", re.I),  # "Arc A770", not the built-in "Arc 140V"
}

_TEST_FILE_BYTES = 256 * 1024**2
_LARGE_FILE_BYTES = 64 * 1024**2
_CHUNK = 4 * 1024**2  # a multiple of every sector size, as unbuffered reading on Windows requires


@dataclass(frozen=True)
class Hardware:
    gpu_vendor: str | None = None  # "nvidia" | "amd" | "intel"
    gpu_name: str | None = None
    vram_total_bytes: int | None = None  # the card's own memory; None for an integrated GPU
    vram_free_bytes: int | None = None
    ram_total_bytes: int | None = None
    ram_free_bytes: int | None = None
    cpu_name: str | None = None
    cpu_threads: int | None = None
    disk_free_bytes: int | None = None  # on the drive that holds the models


@dataclass(frozen=True)
class _Gpu:
    vendor: str
    name: str | None
    total: int | None = None
    free: int | None = None
    integrated: bool = False


def _text(value) -> str | None:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return value.strip() or None if isinstance(value, str) else None


# ---------------------------------------------------------------------- GPUs

def _nvml_gpus() -> list[_Gpu]:
    try:
        import pynvml

        pynvml.nvmlInit()
    except Exception:
        return []
    found = []
    try:
        for index in range(pynvml.nvmlDeviceGetCount()):
            try:  # one broken card must not hide the others
                handle = pynvml.nvmlDeviceGetHandleByIndex(index)
                memory = pynvml.nvmlDeviceGetMemoryInfo(handle)
                total, free = int(memory.total), int(memory.free)
            except Exception:
                continue
            try:
                name = _text(pynvml.nvmlDeviceGetName(handle))
            except Exception:
                name = None
            found.append(_Gpu("nvidia", name, total or None, free if total else None))
    except Exception:
        pass
    finally:
        try:
            pynvml.nvmlShutdown()  # counted: it does not close NVML for other users in this process
        except Exception:
            pass
    return found


def _integrated(vendor: str, name: str | None) -> bool:
    pattern = _DISCRETE.get(vendor)
    if pattern is None:
        return False
    # AMD names its built-in GPUs "... Graphics", also "Radeon RX Vega 11 Graphics".
    if name is None or (vendor == "amd" and name.lower().endswith("graphics")):
        return True
    return not pattern.search(name)


def _registry_value(key, name):
    import winreg

    try:
        return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def _windows_gpus() -> list[_Gpu]:
    found = []
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DISPLAY_CLASS) as adapters:
            names = [winreg.EnumKey(adapters, i) for i in range(winreg.QueryInfoKey(adapters)[0])]
    except Exception:
        return []
    for entry in names:
        if not re.fullmatch(r"\d{4}", entry):  # "Configuration" and "Properties" are not adapters
            continue
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, f"{DISPLAY_CLASS}\\{entry}") as key:
                match = re.search(r"ven_([0-9a-f]{4})", str(_registry_value(key, "MatchingDeviceId")), re.I)
                vendor = VENDORS.get(match.group(1).lower()) if match else None
                if vendor is None:
                    continue
                name = _text(_registry_value(key, "DriverDesc"))
                size = _registry_value(key, "HardwareInformation.qwMemorySize")
        except Exception:
            continue
        if isinstance(size, bytes):  # some drivers store the number as raw bytes
            size = int.from_bytes(size, "little")
        integrated = _integrated(vendor, name)
        # NVIDIA memory comes from NVML only: a driver NVML cannot talk to cannot run a model either.
        usable = isinstance(size, int) and size > 0 and not integrated and vendor != "nvidia"
        found.append(_Gpu(vendor, name, size if usable else None, integrated=integrated))
    return found


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip() or None
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    text = _read(path)
    return int(text) if text and text.isdigit() else None


def _linux_gpus() -> list[_Gpu]:
    found = []
    try:
        cards = sorted(SYS_DRM.glob("card*"))
    except OSError:
        return []
    for card in cards:
        if not re.fullmatch(r"card\d+", card.name):  # card0-DP-1 and the like are sockets, not cards
            continue
        device = card / "device"
        vendor = VENDORS.get((_read(device / "vendor") or "").lower().removeprefix("0x"))
        if vendor is None:
            continue
        name = _read(device / "product_name")  # only some cards have it
        total = free = None
        # amdgpu reports a northbridge voltage ("vddnb") on processors with a built-in GPU and on nothing else.
        integrated = vendor == "amd" and any(_read(p) == "vddnb" for p in device.glob("hwmon/hwmon*/in*_label"))
        if vendor == "amd" and not integrated:
            total = _read_int(device / "mem_info_vram_total") or None
            used = _read_int(device / "mem_info_vram_used")
            if total and used is not None and used <= total:
                free = total - used
        found.append(_Gpu(vendor, name, total, free, integrated))
    return found


def _best_gpu() -> _Gpu | None:
    """The card with the most memory of its own; an integrated GPU only when there is nothing else."""
    nvidia = _nvml_gpus()
    try:
        others = _windows_gpus() if WINDOWS else _linux_gpus() if LINUX else []
    except Exception:
        others = []
    if nvidia:
        others = [gpu for gpu in others if gpu.vendor != "nvidia"]  # the same cards, already listed
    return max(nvidia + others, key=lambda gpu: (gpu.total or 0, not gpu.integrated), default=None)


# ------------------------------------------------------- memory, CPU and disk

def _memory() -> tuple[int | None, int | None]:
    try:
        import psutil

        memory = psutil.virtual_memory()
        return int(memory.total), int(memory.available)
    except Exception:
        return None, None


def _cpu_name() -> str | None:
    try:
        if WINDOWS:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, CPU_KEY) as key:
                return _text(_registry_value(key, "ProcessorNameString"))
        if LINUX:  # ARM boards often have no "model name" line: then it is unknown
            match = re.search(r"^model name\s*:(.+)$", _read(CPUINFO) or "", re.M)
            return _text(match.group(1)) if match else None
    except Exception:
        pass
    return None


def _cpu_threads() -> int | None:
    try:
        import psutil

        return psutil.cpu_count(logical=True)
    except Exception:
        return None


def file_sha256(path) -> str:
    digest = hashlib.sha256()  # hashlib.file_digest would need Python 3.11
    with open(path, "rb") as file:
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def models_dir() -> Path:
    """Where Ollama keeps its models."""
    configured = os.getenv("OLLAMA_MODELS", "").strip()
    if configured:
        return Path(configured)
    account = Path("/usr/share/ollama")  # the home of the Linux installer's service; we may not be allowed inside
    home = Path.home() / ".ollama" / "models"
    return account / ".ollama" / "models" if LINUX and not home.is_dir() and account.is_dir() else home


def _existing_folder() -> Path:
    """The models folder, or before the first download the closest folder above it (the same drive)."""
    folder = models_dir().absolute()
    return next(path for path in (folder, *folder.parents) if os.path.isdir(path))  # False where we may not look


def _disk_free() -> int | None:
    try:
        return shutil.disk_usage(_existing_folder()).free
    except Exception:
        return None


def detect() -> Hardware:
    """Never raises: what cannot be read is None."""
    try:
        gpu = _best_gpu()
    except Exception:
        gpu = None
    ram_total, ram_free = _memory()
    return Hardware(
        gpu_vendor=gpu.vendor if gpu else None,
        gpu_name=gpu.name if gpu else None,
        vram_total_bytes=gpu.total if gpu else None,
        vram_free_bytes=gpu.free if gpu else None,
        ram_total_bytes=ram_total,
        ram_free_bytes=ram_free,
        cpu_name=_cpu_name(),
        cpu_threads=_cpu_threads(),
        disk_free_bytes=_disk_free(),
    )


# ---------------------------------------------------------------- disk speed

def _open_uncached(path: Path):
    """Open for reading around the operating system's cache, as far as the system lets us."""
    if WINDOWS:
        try:
            import ctypes
            import msvcrt
            from ctypes import wintypes

            create = ctypes.WinDLL("kernel32", use_last_error=True).CreateFileW
            create.restype = wintypes.HANDLE
            create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
            # read, shared with readers and writers, existing file, FILE_FLAG_NO_BUFFERING
            handle = create(str(path), 0x80000000, 0x1 | 0x2, None, 3, 0x20000000, None)
            if handle != wintypes.HANDLE(-1).value:
                return open(msvcrt.open_osfhandle(handle, os.O_RDONLY), "rb", buffering=0)
        except Exception:
            pass
    file = open(path, "rb", buffering=0)
    if hasattr(os, "posix_fadvise"):
        try:
            os.posix_fadvise(file.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        except OSError:
            pass
    return file


def _timed_read(path: Path, seconds: float) -> float | None:
    read = 0
    # An mmap starts on a page boundary, which unbuffered reading needs of its buffer.
    with mmap.mmap(-1, _CHUNK) as buffer, _open_uncached(path) as file:
        start = time.perf_counter()
        while time.perf_counter() - start < seconds:
            got = file.readinto(buffer)
            if not got:
                break
            read += got
        elapsed = time.perf_counter() - start
    return read / 1e6 / elapsed if read and elapsed > 0 else None


def _large_file(folder: Path) -> Path | None:
    """A downloaded model, if there is one: reading it costs no writing."""
    try:
        files = [path for path in (folder / "blobs").iterdir() if path.stat().st_size >= _LARGE_FILE_BYTES]
        return max(files, key=lambda path: path.stat().st_size, default=None)
    except OSError:
        return None


def disk_read_mb_s(seconds: float = 2.0) -> float | None:
    """
    Sequential read speed of the drive that holds the models, in MB (10^6 bytes) per second.

    Takes about `seconds`: it reads a downloaded model, or writes a temporary file, reads that
    and always deletes it. The cache is avoided with unbuffered reading on Windows and
    posix_fadvise on Linux. Where that does not work (some file systems, network drives, the
    drive's own cache) the operating system can make the disk look faster than it is.
    """
    try:
        folder = _existing_folder()
        model = _large_file(models_dir())
        if model:
            return _timed_read(model, seconds)
        handle, name = tempfile.mkstemp(prefix="sovereign-speed-", dir=folder)
        try:
            with open(handle, "wb") as file:
                block = os.urandom(_CHUNK)  # random, so a compressing file system cannot shrink it
                deadline = time.perf_counter() + seconds / 2
                written = 0
                while written < _TEST_FILE_BYTES and (not written or time.perf_counter() < deadline):
                    written += file.write(block)
                file.flush()
                os.fsync(file.fileno())
            return _timed_read(Path(name), seconds / 2)
        finally:
            os.unlink(name)
    except Exception:
        return None
