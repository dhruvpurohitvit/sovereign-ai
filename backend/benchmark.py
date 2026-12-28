"""
Short measurement of the installed models on this computer:  python -m backend.benchmark [--model TAG]

A result is published (saved, and used by the presets) only when it can be trusted: enough repeats inside
the time box, no other work on the GPU, and the model where it is said to be. Otherwise the reason is printed
and nothing is saved. Results belong to one model digest, one computer and one version of Ollama.

It empties the GPU first, so Ollama unloads whatever it had loaded. Do not chat while it runs.
"""

from __future__ import annotations

import argparse
import json
import os
import posixpath
import statistics
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from backend import hardware, model_config, ollama_guard
from backend.inference.ollama import OllamaBackend

TASKS = Path(__file__).with_name("benchmark_tasks.json")

BOX_SECONDS = 600  # per model, with loading
REPEATS = 5
FEWEST_REPEATS = 3
CONTEXT_TOKENS = 8192
GENERATE_TOKENS = 160
FEWEST_GENERATED = 64  # a shorter answer is mostly timing noise
FEWEST_PROMPT_TOKENS = 500

BUSY_PERCENT = 15  # GPU use while our model is not even loaded
OTHER_VRAM_BYTES = 2_500_000_000  # a desktop with a browser stays below this
VRAM_DRIFT_BYTES = 700_000_000  # between before and after: more means that something else came or went
ON_GPU = 0.999
SAMPLE_SECONDS = 0.2
SETTLE_SECONDS = 2  # the driver returns the memory a little after the model is gone
LARGEST_JUMP = 1.5  # fastest against slowest repeat; more means that something else took part of the computer

# Fixed text, so that results can be compared. About a thousand tokens.
_PARAGRAPH = (
    "Section {n}. The river station records the water level every {a} minutes and stores each value with the time, "
    "the sensor number and a quality mark. When two sensors differ by more than {b} millimetres, the operator on duty "
    "compares them with the painted gauge at the bridge and writes the reason for the difference into the log. "
    "Pumps start in a fixed order, the oldest first, and each one rests for {c} minutes after a run so that its motor "
    "can cool. A weekly report lists rainfall, energy use, repairs and the names of everyone who changed a setting. "
)
_PROMPT = "".join(_PARAGRAPH.format(n=n, a=n + 4, b=3 * n + 7, c=2 * n + 11) for n in range(1, 10))
_QUESTION = "\nExplain in at least three hundred words how this station works and what could go wrong."

_TOOL_INSTRUCTIONS = ("You are an offline assistant with tools. Call one tool when it can do what the user asks. "
                      "If no tool fits, answer in words.")


class NotPublished(Exception):
    """The measurement cannot be trusted. The message says why."""


# ------------------------------------------------------------------- the state of the GPU

def gpu_state() -> dict:
    """What NVML says about the busiest NVIDIA card. A value that cannot be read is None."""
    state = {"utilisation_percent": None, "temperature_c": None, "driver": None}
    try:
        import pynvml

        pynvml.nvmlInit()
    except Exception:
        return state
    try:
        cards = [pynvml.nvmlDeviceGetHandleByIndex(index) for index in range(pynvml.nvmlDeviceGetCount())]
        for name, read in (
            ("utilisation_percent", lambda: max(pynvml.nvmlDeviceGetUtilizationRates(card).gpu for card in cards)),
            ("temperature_c", lambda: max(pynvml.nvmlDeviceGetTemperature(card, pynvml.NVML_TEMPERATURE_GPU)
                                          for card in cards)),
            ("driver", pynvml.nvmlSystemGetDriverVersion),
        ):
            try:
                value = read()
                state[name] = value.decode() if isinstance(value, bytes) else value
            except Exception:
                pass
    except Exception:
        pass
    finally:
        try:
            pynvml.nvmlShutdown()
        except Exception:
            pass
    return state


def _vram_used(computer: hardware.Hardware) -> int | None:
    if computer.vram_total_bytes is None or computer.vram_free_bytes is None:
        return None
    return computer.vram_total_bytes - computer.vram_free_bytes


def _quiet_gpu(when: str) -> tuple[dict, int | None]:
    """The GPU's state without any model loaded. Raises NotPublished when something else is using it."""
    states = []
    for _ in range(5):  # one reading can catch a window being redrawn
        states.append(gpu_state())
        time.sleep(SAMPLE_SECONDS)
    known = [s["utilisation_percent"] for s in states if s["utilisation_percent"] is not None]
    state = {**states[-1], "utilisation_percent": statistics.median(known) if known else None}
    used = _vram_used(hardware.detect())
    if known and state["utilisation_percent"] > BUSY_PERCENT:
        raise NotPublished(f"another program was using the GPU {when} ({state['utilisation_percent']:.0f} % busy)")
    if used is not None and used > OTHER_VRAM_BYTES:
        raise NotPublished(f"other programs held {used / 1e9:.1f} GB of the graphics card's memory {when}")
    return state, used


def _runtime_memory(url: str) -> int | None:
    """Memory of Ollama and the programs it started, or None when the system does not let us see it."""
    try:
        import psutil

        port = int(url.rsplit(":", 1)[1])
        owners = {c.pid for c in psutil.net_connections("tcp")
                  if c.status == psutil.CONN_LISTEN and c.laddr.port == port and c.pid}
        family = {p for pid in owners for p in (psutil.Process(pid), *psutil.Process(pid).children(recursive=True))}
        return sum(process.memory_info().rss for process in family) or None
    except Exception:
        return None


class _Sampler:
    """Highest memory use between start and stop, read on a thread of its own."""

    def __init__(self, url: str):
        self.url = url
        self.peak = {"gpu_bytes": None, "process_bytes": None, "system_ram_bytes": None}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        stopping = False
        while True:
            now = hardware.detect()
            ram = now.ram_total_bytes - now.ram_free_bytes if now.ram_total_bytes and now.ram_free_bytes else None
            seen = {"gpu_bytes": _vram_used(now), "process_bytes": _runtime_memory(self.url), "system_ram_bytes": ram}
            for name, value in seen.items():
                if value is not None:
                    self.peak[name] = max(value, self.peak[name] or 0)
            if stopping:
                return
            stopping = self._stop.wait(SAMPLE_SECONDS)  # and one last look, with the model still loaded

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()


# ---------------------------------------------------------------------- the model's results

def _spread(values: list[float]) -> dict:
    return {"median": round(statistics.median(values), 3), "min": round(min(values), 3),
            "max": round(max(values), 3), "repeats": len(values)}


def _run_once(backend: OllamaBackend, tag: str, number: int, out_of_time) -> dict | None:
    """One timed answer, or None when the time box closed."""
    started, first = time.perf_counter(), None

    def receive(message: dict) -> None:
        nonlocal first
        if first is None and (message.get("content") or message.get("thinking")):
            first = time.perf_counter() - started

    final = backend.chat({
        "model": tag,
        # The number comes first: Ollama reuses a prompt it has seen, and then there is nothing to measure.
        "messages": [{"role": "user", "content": f"Run {number} of the station report.\n{_PROMPT}{_QUESTION}"}],
        "options": {"temperature": 0, "seed": number, "num_ctx": CONTEXT_TOKENS, "num_predict": GENERATE_TOKENS},
    }, receive, out_of_time)
    if final is None:
        return None
    fresh = final.get("prompt_eval_count", 0) - final.get("prompt_eval_cached_count", 0)
    written = final.get("eval_count", 0)
    if fresh < FEWEST_PROMPT_TOKENS or written < FEWEST_GENERATED or first is None \
            or not final.get("prompt_eval_duration") or not final.get("eval_duration"):
        raise NotPublished(f"an answer was too short to time ({fresh} tokens read, {written} written)")
    return {"prompt_tokens": fresh, "prompt": fresh / final["prompt_eval_duration"] * 1e9,
            "generation": written / final["eval_duration"] * 1e9, "first": first}


def _argument_ok(rule: dict, value) -> bool:
    if not isinstance(value, str):
        return False
    if "equals" in rule:
        return value.strip().lower() == rule["equals"].lower()
    if "contains" in rule:
        return all(part.lower() in value.lower() for part in rule["contains"])
    clean = [posixpath.normpath(path.replace("\\", "/")).strip("/").lower() for path in (value, rule["path"])]
    return clean[0] == clean[1]


def tool_call_ok(task: dict, calls: list[dict]) -> bool:
    """Exactly one call of the right tool with the right arguments, or none when no tool fits."""
    if task["tool"] is None:
        return not calls
    if len(calls) != 1 or calls[0].get("name") != task["tool"]:
        return False
    arguments = calls[0].get("arguments")
    return isinstance(arguments, dict) and set(arguments) == set(task["args"]) and all(
        _argument_ok(rule, arguments[name]) for name, rule in task["args"].items())


def _tool_accuracy(backend: OllamaBackend, tag: str, out_of_time) -> tuple[float | None, str]:
    if "tools" not in backend.capabilities(tag):
        return None, "this model cannot call tools"
    data = json.loads(TASKS.read_text(encoding="utf-8"))
    correct = 0
    for task in data["tasks"]:
        calls: list[dict] = []
        final = backend.chat({
            "model": tag, "tools": [{"type": "function", "function": tool} for tool in data["tools"]],
            "messages": [{"role": "system", "content": _TOOL_INSTRUCTIONS},
                         {"role": "user", "content": task["prompt"]}],
            "options": {"temperature": 0, "seed": 1, "num_ctx": CONTEXT_TOKENS, "num_predict": 256},
        }, lambda message, calls=calls: calls.extend(c.get("function") or {} for c in message.get("tool_calls") or []),
            out_of_time)
        if final is None:
            return None, "the time box closed before all tool tasks were done"
        correct += tool_call_ok(task, calls)
    return round(correct / len(data["tasks"]), 3), f"{correct} of {len(data['tasks'])} tasks"


# ------------------------------------------------------------------- one whole measurement

def _loaded(backend: OllamaBackend) -> list[dict]:
    return backend.call("/api/ps").get("models") or []


def _unload_all(backend: OllamaBackend, seconds: float = 30) -> None:
    deadline = time.monotonic() + seconds
    unloaded = False
    while models := _loaded(backend):
        if time.monotonic() > deadline:
            raise NotPublished("Ollama did not unload " + ", ".join(m["name"] for m in models))
        for model in models:
            backend.call("/api/generate", {"model": model["name"], "keep_alive": 0}, timeout=seconds)
        unloaded = True
        time.sleep(0.2)
    if unloaded:
        time.sleep(SETTLE_SECONDS)


def _placement(backend: OllamaBackend, tag: str, computer: hardware.Hardware, partly_on_cpu: bool) -> tuple[str, float]:
    """Where the model really is, from Ollama itself: "gpu", "split" or "cpu", and its share on the GPU."""
    models = _loaded(backend)
    others = [m["name"] for m in models if m["name"] != tag]
    if others:
        raise NotPublished("Ollama was also running " + ", ".join(others))
    mine = next((m for m in models if m["name"] == tag), None)
    if not mine or not mine.get("size"):
        raise NotPublished("the model was unloaded during the measurement")
    share = round(mine.get("size_vram", 0) / mine["size"], 3)
    place = "gpu" if share >= ON_GPU else "split" if share > 0 else "cpu"
    if place != "gpu" and computer.vram_total_bytes and not partly_on_cpu:
        raise NotPublished(f"only {share:.0%} of the model was on the graphics card. "
                           "If that is intended, say so with --partly-on-cpu")
    return place, share


def _observe(backend: OllamaBackend, tag: str, computer: hardware.Hardware, partly_on_cpu: bool,
             box_seconds: float, out_of_time) -> dict:
    """Load the model and time it. Everything here happens while the sampler watches the memory."""
    if _run_once(backend, tag, 0, out_of_time) is None:  # loads the model; not counted
        raise NotPublished(f"loading and warming up took longer than {box_seconds:.0f} seconds")
    place, share = _placement(backend, tag, computer, partly_on_cpu)
    runs: list[dict] = []
    while len(runs) < REPEATS and (run := _run_once(backend, tag, len(runs) + 1, out_of_time)):
        runs.append(run)
    if len(runs) < FEWEST_REPEATS:
        raise NotPublished(f"only {len(runs)} of {FEWEST_REPEATS} repeats fit into {box_seconds:.0f} seconds")
    under_load = gpu_state()
    speeds = [run["generation"] for run in runs]
    if max(speeds) > LARGEST_JUMP * min(speeds):
        raise NotPublished(f"the speed jumped between {min(speeds):.0f} and {max(speeds):.0f} tokens per second")
    accuracy, accuracy_note = _tool_accuracy(backend, tag, out_of_time)
    if _placement(backend, tag, computer, partly_on_cpu) != (place, share):
        raise NotPublished("the model moved between the graphics card and the processor")
    return {
        "placement": place,
        "share_on_gpu": share,
        "prompt_tokens": runs[0]["prompt_tokens"],
        "prompt_tokens_per_s": _spread([run["prompt"] for run in runs]),
        "generation_tokens_per_s": _spread(speeds),
        "first_token_s": _spread([run["first"] for run in runs]),
        "tool_accuracy": accuracy,
        "tool_accuracy_note": accuracy_note,
        "gpu": {"under_load": under_load},
    }


def measure(tag: str, *, partly_on_cpu: bool = False, box_seconds: float = BOX_SECONDS) -> dict:
    """Measure one installed model. Raises NotPublished, or ConnectionError when Ollama is not reachable."""
    url = model_config.OLLAMA_URL
    if not ollama_guard.is_this_computer(url):
        raise NotPublished("Ollama runs on another computer, so this computer's hardware says nothing about it")
    deadline = time.monotonic() + box_seconds

    def out_of_time() -> bool:
        return time.monotonic() > deadline

    backend = OllamaBackend(url, tag, slots=1)
    version, digests = _runtime(backend)
    if tag not in digests:
        raise NotPublished(f"{tag} is not installed")
    if "completion" not in backend.capabilities(tag):
        raise NotPublished(f"{tag} does not write text")
    _unload_all(backend)
    computer = hardware.detect()
    before, used_before = _quiet_gpu("before the measurement")
    try:
        with _Sampler(url) as sampler:
            seen = _observe(backend, tag, computer, partly_on_cpu, box_seconds, out_of_time)
    finally:
        try:
            _unload_all(backend)
        except (NotPublished, ConnectionError, RuntimeError):
            pass  # the reason that ended the measurement matters more; the check below still sees a full GPU
    after, used_after = _quiet_gpu("after the measurement")
    if used_before is not None and used_after is not None and abs(used_after - used_before) > VRAM_DRIFT_BYTES:
        raise NotPublished("another program started or stopped using the graphics card's memory meanwhile")
    return {
        "model": tag,
        "digest": digests[tag],
        "ollama": version,
        "hardware": _hardware_key(computer),
        "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "context_tokens": CONTEXT_TOKENS,
        "peak_memory": sampler.peak,
        **seen,
        "gpu": {"before": before, **seen["gpu"], "after": after, "memory_used_before_bytes": used_before,
                # Without NVML nobody can say that the GPU was idle; the reader has to know.
                "other_work_checked": not computer.gpu_vendor or before["utilisation_percent"] is not None},
    }


# --------------------------------------------------------------------- saved results

def results_path() -> Path:
    database = os.environ.get("SOVEREIGN_DB_PATH")
    folder = Path(database).parent if database else Path(__file__).resolve().parent.parent / "storage"
    return folder / "benchmarks.json"


def _runtime(backend: OllamaBackend) -> tuple[str, dict[str, str]]:
    """Ollama's version, and the digest of every installed model."""
    version = backend.call("/api/version", timeout=2)["version"]
    return version, {m["name"]: m["digest"] for m in backend.call("/api/tags", timeout=2).get("models") or []}


def _hardware_key(computer: hardware.Hardware) -> str:
    size = lambda value: f"{round(value / 1024**3)} GB" if value else "unknown"  # noqa: E731
    return (f"{computer.gpu_name or 'no GPU'}, {size(computer.vram_total_bytes)} | "
            f"{computer.cpu_name or 'unknown CPU'}, {size(computer.ram_total_bytes)}")


def _saved() -> list[dict]:
    try:
        saved = json.loads(results_path().read_text(encoding="utf-8"))
        return [entry for entry in saved if isinstance(entry["generation_tokens_per_s"]["median"], (int, float))
                and isinstance(entry["first_token_s"]["median"], (int, float))
                and entry["placement"] in ("gpu", "split", "cpu")
                and {"model", "digest", "ollama", "hardware", "tool_accuracy"} <= set(entry)]
    except (OSError, ValueError, KeyError, TypeError):  # missing or damaged: measure again
        return []


def save(result: dict) -> None:
    """Replaces the model's older result, which belonged to another version, computer or runtime."""
    entries = [entry for entry in _saved() if entry["model"] != result["model"]] + [result]
    path = results_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".new")
    temporary.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    temporary.replace(path)


def current(computer: hardware.Hardware | None = None) -> dict[str, dict]:
    """{tag: result} for installed models whose digest, computer and runtime are still the measured ones."""
    url = model_config.OLLAMA_URL
    entries = _saved()
    if not entries or not ollama_guard.is_this_computer(url):
        return {}
    try:
        version, digests = _runtime(OllamaBackend(url))
    except (OSError, RuntimeError, ValueError, KeyError):
        return {}  # without Ollama nobody can say whether a result still applies
    key = _hardware_key(computer or hardware.detect())
    return {entry["model"]: entry for entry in entries
            if entry["ollama"] == version and entry["hardware"] == key
            and digests.get(entry["model"]) == entry["digest"]}


# ---------------------------------------------------------------------- command line

def _report(result: dict) -> str:
    accuracy = result["tool_accuracy"]
    return (f"  reads {result['prompt_tokens_per_s']['median']:.0f} and writes "
            f"{result['generation_tokens_per_s']['median']:.1f} tokens per second, first word after "
            f"{result['first_token_s']['median']:.2f} s, tool tasks: "
            f"{result['tool_accuracy_note'] if accuracy is None else f'{accuracy:.0%} correct'}\n"
            f"  runs on: {result['placement']} ({result['share_on_gpu']:.0%} on the graphics card)"
            + ("" if result["gpu"]["other_work_checked"] else
               "\n  ! This graphics card does not tell how busy it is, so other work on it could not be ruled out."))


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m backend.benchmark", description=__doc__.splitlines()[1])
    parser.add_argument("--model", metavar="TAG", help="measure this model again, even if a current result exists")
    parser.add_argument("--partly-on-cpu", action="store_true",
                        help="accept and record a model that does not fit completely on the graphics card")
    options = parser.parse_args(arguments)
    try:
        if options.model:
            tags = [options.model if ":" in options.model else f"{options.model}:latest"]
        else:
            done = current()
            tags = [tag for tag in _runtime(OllamaBackend(model_config.OLLAMA_URL))[1] if tag not in done]
            for tag in done:
                print(f"{tag}: already measured on this computer")
        failed = False
        for tag in tags:
            print(f"{tag}: measuring, at most {BOX_SECONDS // 60} minutes...", flush=True)
            try:
                result = measure(tag, partly_on_cpu=options.partly_on_cpu)
            except (NotPublished, RuntimeError) as error:
                print(f"  not published: {error}")
                failed = True
                continue
            save(result)
            print(_report(result))
    except ConnectionError as error:
        print(error)
        return 1
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
