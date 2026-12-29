"""Hardware detection, on faked drivers: the results must not depend on the computer running the tests."""

import sys
from types import SimpleNamespace

import pytest

from backend import hardware, model_config

GB = 1024**3


class FakeNvml:
    def __init__(self, *cards, init_error=None, broken=()):
        self.cards, self.init_error, self.broken = cards, init_error, broken
        self.open = 0

    def nvmlInit(self):
        if self.init_error:
            raise self.init_error
        self.open += 1

    def nvmlShutdown(self):
        self.open -= 1

    def nvmlDeviceGetCount(self):
        return len(self.cards)

    def nvmlDeviceGetHandleByIndex(self, index):
        if index in self.broken:
            raise RuntimeError("GPU is lost")
        return index

    def nvmlDeviceGetMemoryInfo(self, index):
        total = self.cards[index][1]
        return SimpleNamespace(total=total, free=total // 2, used=total - total // 2)

    def nvmlDeviceGetName(self, index):
        return self.cards[index][0].encode()


class FakeKey:
    def __init__(self, path):
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def fake_winreg(adapters, cpu="Test CPU  "):
    """adapters: {"0000": {value name: value}}"""

    def open_key(_, path):
        if path == hardware.CPU_KEY or path == hardware.DISPLAY_CLASS or path.rsplit("\\", 1)[1] in adapters:
            return FakeKey(path)
        raise OSError(path)

    def query(key, name):
        values = {"ProcessorNameString": cpu} if key.path == hardware.CPU_KEY else adapters[key.path.rsplit("\\", 1)[1]]
        if name not in values:
            raise OSError(name)
        return values[name], 0

    names = [*adapters, "Configuration"]
    return SimpleNamespace(HKEY_LOCAL_MACHINE=0, OpenKey=open_key, QueryValueEx=query,
                           QueryInfoKey=lambda key: (len(names), 0, 0), EnumKey=lambda key, i: names[i])


def adapter(vendor, name, size=None):
    values = {"MatchingDeviceId": rf"PCI\VEN_{vendor}&DEV_0001", "DriverDesc": name}
    if size is not None:
        values["HardwareInformation.qwMemorySize"] = size
    return values


AMD_CARD = adapter("1002", "AMD Radeon RX 7900 XTX", 24 * GB)
AMD_APU = adapter("1002", "AMD Radeon(TM) 890M Graphics", GB // 2)
INTEL_APU = adapter("8086", "Intel(R) Iris(R) Xe Graphics", GB)
NVIDIA_ENTRY = adapter("10de", "NVIDIA GeForce RTX 4060", 8 * GB)


@pytest.fixture
def windows(monkeypatch):
    def set_up(nvml=None, adapters=None):
        monkeypatch.setattr(hardware, "WINDOWS", True)
        monkeypatch.setattr(hardware, "LINUX", False)
        monkeypatch.setitem(sys.modules, "pynvml", nvml)  # None makes the import fail
        monkeypatch.setitem(sys.modules, "winreg", fake_winreg(adapters or {}))
        return hardware.detect()

    return set_up


def test_nvidia_comes_from_nvml(windows):
    nvml = FakeNvml(("NVIDIA GeForce RTX 4060", 8 * GB))
    found = windows(nvml, {"0000": NVIDIA_ENTRY})
    assert (found.gpu_vendor, found.gpu_name) == ("nvidia", "NVIDIA GeForce RTX 4060")
    assert (found.vram_total_bytes, found.vram_free_bytes) == (8 * GB, 4 * GB)
    assert found.cpu_name == "Test CPU"
    assert nvml.open == 0


@pytest.mark.parametrize("size", [24 * GB, (24 * GB).to_bytes(8, "little")])
def test_amd_card_comes_from_the_registry(windows, size):
    found = windows(adapters={"0000": {**AMD_CARD, "HardwareInformation.qwMemorySize": size}})
    assert (found.gpu_vendor, found.vram_total_bytes, found.vram_free_bytes) == ("amd", 24 * GB, None)


@pytest.mark.parametrize("entry, vendor", [(AMD_APU, "amd"), (INTEL_APU, "intel"),
                                           (adapter("1002", "AMD Radeon RX Vega 11 Graphics", 2 * GB), "amd"),
                                           (adapter("8086", "Intel(R) Arc(TM) 140V GPU", 8 * GB), "intel")])
def test_integrated_gpu_has_no_memory_of_its_own(windows, entry, vendor):
    found = windows(adapters={"0000": entry})
    assert (found.gpu_vendor, found.vram_total_bytes, found.vram_free_bytes) == (vendor, None, None)


def test_intel_arc_card(windows):
    found = windows(adapters={"0000": adapter("8086", "Intel(R) Arc(TM) A770 Graphics", 16 * GB)})
    assert found.vram_total_bytes == 16 * GB


def test_card_with_most_memory_wins(windows):
    found = windows(FakeNvml(("small", 8 * GB), ("big", 12 * GB)), {"0000": AMD_APU, "0001": NVIDIA_ENTRY})
    assert (found.gpu_name, found.vram_total_bytes) == ("big", 12 * GB)
    found = windows(FakeNvml(("small", 8 * GB)), {"0000": AMD_CARD})
    assert (found.gpu_vendor, found.vram_total_bytes) == ("amd", 24 * GB)


def test_no_gpu_and_virtual_adapters(windows):
    for adapters in ({}, {"0000": {"DriverDesc": "Microsoft Basic Display Adapter"}},
                     {"0000": adapter("1414", "Virtual", GB)}):
        found = windows(adapters=adapters)
        assert (found.gpu_vendor, found.gpu_name, found.vram_total_bytes) == (None, None, None)


@pytest.mark.parametrize("nvml", [None, FakeNvml(init_error=RuntimeError("driver not loaded")),
                                  FakeNvml(("x", 8 * GB), broken=(0,))])
def test_broken_nvidia_driver_names_the_card_and_guesses_no_memory(windows, nvml):
    found = windows(nvml, {"0000": AMD_APU, "0001": NVIDIA_ENTRY})
    assert (found.gpu_vendor, found.vram_total_bytes) == ("nvidia", None)


def test_one_lost_card_does_not_hide_the_other(windows):
    found = windows(FakeNvml(("lost", 24 * GB), ("works", 8 * GB), broken=(0,)))
    assert found.gpu_name == "works"


def test_every_failure_is_none(monkeypatch):
    def fail(*_, **__):
        raise OSError("broken")

    broken = SimpleNamespace(HKEY_LOCAL_MACHINE=0, OpenKey=fail, QueryValueEx=fail)
    monkeypatch.setattr(hardware, "WINDOWS", True)
    monkeypatch.setitem(sys.modules, "pynvml", None)
    monkeypatch.setitem(sys.modules, "winreg", broken)
    monkeypatch.setitem(sys.modules, "psutil", None)
    monkeypatch.setattr(hardware.shutil, "disk_usage", fail)
    assert hardware.detect() == hardware.Hardware()


def sysfs(root, card, vendor, **files):
    device = root / card / "device"
    device.mkdir(parents=True)
    for name, value in {"vendor": vendor, **files}.items():
        path = device / name.replace("__", "/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{value}\n", encoding="utf-8")


@pytest.fixture
def linux(monkeypatch, tmp_path):
    monkeypatch.setattr(hardware, "WINDOWS", False)
    monkeypatch.setattr(hardware, "LINUX", True)
    monkeypatch.setattr(hardware, "SYS_DRM", tmp_path / "drm")
    monkeypatch.setattr(hardware, "CPUINFO", tmp_path / "cpuinfo")
    monkeypatch.setitem(sys.modules, "pynvml", None)
    (tmp_path / "cpuinfo").write_text("processor\t: 0\nmodel name\t: Test CPU\n", encoding="utf-8")
    return tmp_path / "drm"


def test_linux_amd_card_next_to_an_integrated_one(linux):
    sysfs(linux, "card0", "0x1002", mem_info_vram_total=32 * GB, hwmon__hwmon3__in1_label="vddnb")
    sysfs(linux, "card1", "0x1002", mem_info_vram_total=16 * GB, mem_info_vram_used=GB,
          hwmon__hwmon4__in0_label="vddgfx", product_name="Radeon RX 7800 XT")
    sysfs(linux, "card1-DP-1", "0x1002", mem_info_vram_total=64 * GB)
    found = hardware.detect()
    assert (found.gpu_name, found.vram_total_bytes, found.vram_free_bytes) == ("Radeon RX 7800 XT", 16 * GB, 15 * GB)
    assert found.cpu_name == "Test CPU"


@pytest.mark.parametrize("vendor, files", [
    ("0x1002", {"mem_info_vram_total": 4 * GB, "hwmon__hwmon0__in1_label": "vddnb"}),
    ("0x8086", {}),
    ("0x10de", {}),  # NVIDIA without a working NVML
])
def test_linux_gpu_without_readable_memory_of_its_own(linux, vendor, files):
    sysfs(linux, "card0", vendor, **files)
    found = hardware.detect()
    assert found.gpu_vendor == hardware.VENDORS[vendor[2:]]
    assert found.vram_total_bytes is None


def test_linux_without_a_gpu_or_sysfs(linux):
    assert hardware.detect().gpu_vendor is None


def test_disk_space_is_measured_where_the_models_will_be(monkeypatch, tmp_path):
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path / "not" / "yet"))
    asked = []
    monkeypatch.setattr(hardware.shutil, "disk_usage", lambda path: asked.append(path) or SimpleNamespace(free=7))
    assert hardware.detect().disk_free_bytes == 7
    assert asked == [tmp_path]


@pytest.fixture
def small_files(monkeypatch, tmp_path):
    monkeypatch.setenv("OLLAMA_MODELS", str(tmp_path))
    monkeypatch.setattr(hardware, "_TEST_FILE_BYTES", 2 * hardware._CHUNK)
    monkeypatch.setattr(hardware, "_LARGE_FILE_BYTES", 1024)
    return tmp_path


def test_disk_speed_deletes_its_temporary_file(small_files):
    assert hardware.disk_read_mb_s(seconds=0.2) > 0
    assert list(small_files.iterdir()) == []


def test_disk_speed_reads_an_existing_model_and_leaves_it(small_files):
    (small_files / "blobs").mkdir()
    model = small_files / "blobs" / "sha256-1"
    model.write_bytes(b"x" * 12345)  # not a multiple of the sector size
    assert hardware.disk_read_mb_s(seconds=0.2) > 0
    assert model.read_bytes() == b"x" * 12345
    assert [p.name for p in small_files.iterdir()] == ["blobs"]


def test_disk_speed_failure_is_none_and_leaves_nothing(small_files, monkeypatch):
    monkeypatch.setattr(hardware, "_timed_read", lambda *_: (_ for _ in ()).throw(OSError("bad sector")))
    assert hardware.disk_read_mb_s(seconds=0.2) is None
    assert list(small_files.iterdir()) == []


def test_tier_follows_the_detected_card(monkeypatch):
    monkeypatch.delenv("SOVEREIGN_TIER", raising=False)
    monkeypatch.setattr(hardware, "detect", lambda: hardware.Hardware(gpu_vendor="amd", vram_total_bytes=24 * GB))
    assert model_config.select_tier().name == "large"
