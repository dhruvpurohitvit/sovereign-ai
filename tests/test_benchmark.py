"""The benchmark against the imitated Ollama, with faked hardware. No number here is a real measurement."""

import itertools
import json
from dataclasses import replace

import pytest
from test_ollama_backend import S, FakeOllama

from backend import benchmark, hardware, model_config
from evals import metrics

GB = 1024**3
LAPTOP = hardware.Hardware("nvidia", "RTX 4060", 8 * GB, 7 * GB, 32 * GB, 20 * GB, "Some CPU", 16, 500 * GB)
TAG = "qwen3:8b"


def right_calls(body):
    """Answers every tool task correctly."""
    if "tools" not in body:
        return ["word "] * 3
    prompt = body["messages"][-1]["content"]
    task = next(t for t in json.loads(benchmark.TASKS.read_text(encoding="utf-8"))["tasks"] if t["prompt"] == prompt)
    if task["tool"] is None:
        return ["No tool fits."]
    values = {name: next(iter(rule.values())) for name, rule in task["args"].items()}
    arguments = {name: value[0] if isinstance(value, list) else value for name, value in values.items()}
    return [{"content": "", "tool_calls": [{"function": {"name": task["tool"], "arguments": arguments}}]}]


@pytest.fixture
def ollama(monkeypatch, tmp_path):
    fake = FakeOllama()
    fake.answer = right_calls
    fake.computer = LAPTOP
    fake.gpu = {"utilisation_percent": 1, "temperature_c": 50, "driver": "1.0"}
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(tmp_path / "app.db"))
    monkeypatch.setattr(model_config, "OLLAMA_URL", fake.url)
    monkeypatch.setattr(hardware, "detect", lambda: replace(
        fake.computer, vram_free_bytes=fake.computer.vram_free_bytes and
        fake.computer.vram_free_bytes - (5 * GB if TAG in fake.loaded else 0)))
    monkeypatch.setattr(benchmark, "gpu_state", lambda: dict(fake.gpu))
    monkeypatch.setattr(benchmark, "SETTLE_SECONDS", 0)
    monkeypatch.setattr(benchmark, "SAMPLE_SECONDS", 0.01)
    monkeypatch.setattr(benchmark, "_runtime_memory", lambda url: 3 * GB)
    yield fake
    fake.close()


def test_a_measurement_records_everything(ollama):
    speeds = itertools.chain([1], itertools.cycle([2, 2.2, 1.8]))  # the slow warm-up must not count
    ollama.final = lambda body: {"done_reason": "stop", "total_duration": 3 * S, "prompt_eval_count": 1100,
                                 "prompt_eval_cached_count": 100, "prompt_eval_duration": S, "eval_count": 160,
                                 "eval_duration": int(160 / (80 * (1 if "tools" in body else next(speeds))) * S)}
    result = benchmark.measure(TAG)
    assert result["prompt_tokens_per_s"]["median"] == 1000  # tokens taken from the cache were not read
    assert result["generation_tokens_per_s"] == {"median": 160, "min": 144, "max": 176, "repeats": 5}
    assert result["first_token_s"]["repeats"] == 5
    assert result["placement"] == "gpu" and result["tool_accuracy"] == 1.0
    assert result["peak_memory"]["gpu_bytes"] == 6 * GB and result["peak_memory"]["process_bytes"] == 3 * GB
    assert result["gpu"]["before"]["temperature_c"] == 50 and result["gpu"]["other_work_checked"] is True
    prompts = [body["messages"][0]["content"] for body in ollama.chats if "tools" not in body]
    assert len(prompts) == 6 and len({prompt[:10] for prompt in prompts}) == 6  # no two share a cached beginning
    assert not ollama.loaded


@pytest.mark.parametrize("situation, reason", [
    (lambda o: o.gpu.update(utilisation_percent=60), "using the GPU"),
    (lambda o: setattr(o, "computer", replace(LAPTOP, vram_free_bytes=3 * GB)), "other programs held"),
    (lambda o: setattr(o, "share", 0.7), "70% of the model"),
    (lambda o: setattr(o, "share", 0.0), "0% of the model"),
    (lambda o: setattr(o, "models", {}), "not installed"),
    (lambda o: setattr(o, "capabilities", ["embedding"]), "does not write text"),
    (lambda o: setattr(o, "final", lambda body: {"prompt_eval_count": 1000, "eval_count": 3}), "too short"),
])
def test_an_untrustworthy_measurement_is_refused(ollama, situation, reason, capsys):
    situation(ollama)
    with pytest.raises(benchmark.NotPublished, match=reason):
        benchmark.measure(TAG)
    assert benchmark.main(["--model", TAG]) == 1
    assert "not published" in capsys.readouterr().out
    assert not benchmark.results_path().exists()


def test_other_work_that_appears_meanwhile_is_noticed(ollama):
    def answer(body):
        if "tools" in body:
            ollama.computer = replace(LAPTOP, vram_free_bytes=6 * GB)  # a game took one more GB
        return right_calls(body)

    ollama.answer = answer
    with pytest.raises(benchmark.NotPublished, match="another program"):
        benchmark.measure(TAG)


def test_a_second_model_in_ollama_is_noticed(ollama):
    def answer(body):
        ollama.loaded["other:1b"] = 1.0
        return right_calls(body)

    ollama.answer = answer
    with pytest.raises(benchmark.NotPublished, match="other:1b"):
        benchmark.measure(TAG)


def test_jumping_speeds_are_refused(ollama):
    durations = itertools.cycle([1, 4])
    ollama.final = lambda body: {"prompt_eval_count": 1000, "prompt_eval_duration": S, "eval_count": 160,
                                 "eval_duration": next(durations) * S}
    with pytest.raises(benchmark.NotPublished, match="jumped"):
        benchmark.measure(TAG)


def test_partly_on_the_cpu_is_published_only_when_said(ollama):
    ollama.share = 0.4
    result = benchmark.measure(TAG, partly_on_cpu=True)
    assert result["placement"] == "split" and result["share_on_gpu"] == 0.4


def test_a_computer_without_a_gpu_needs_no_permission(ollama):
    ollama.computer = hardware.Hardware(ram_total_bytes=16 * GB, ram_free_bytes=8 * GB)
    ollama.share = 0.0
    result = benchmark.measure(TAG)
    assert result["placement"] == "cpu" and result["peak_memory"]["gpu_bytes"] is None


def test_the_time_box_is_kept(ollama):
    ollama.hold.clear()  # never answers
    with pytest.raises(benchmark.NotPublished, match="longer than"):
        benchmark.measure(TAG, box_seconds=1)
    assert ollama.hung_up.wait(5)


def test_another_computers_ollama_is_refused(monkeypatch):
    monkeypatch.setattr(benchmark.model_config, "OLLAMA_URL", "http://192.168.1.20:11434")
    with pytest.raises(benchmark.NotPublished, match="another computer"):
        benchmark.measure(TAG)


def test_a_result_is_dropped_when_model_computer_or_runtime_changes(ollama, capsys):
    assert benchmark.main([]) == 0
    assert set(benchmark.current()) == {TAG}
    asked = len(ollama.chats)
    assert benchmark.main([]) == 0 and len(ollama.chats) == asked  # nothing to do
    assert "already measured" in capsys.readouterr().out

    ollama.version = "0.41.0"
    assert benchmark.current() == {}
    ollama.version = "0.40.0"
    ollama.models = {TAG: "b" * 64}
    assert benchmark.current() == {}
    ollama.models = {TAG: "a" * 64}
    assert benchmark.current(replace(LAPTOP, gpu_name="RTX 5090")) == {}
    assert set(benchmark.current()) == {TAG}
    benchmark.results_path().write_text('[{"model": 1}]', encoding="utf-8")
    assert benchmark.current() == {}  # damaged: as if never measured


def test_without_ollama_the_command_says_so(ollama, monkeypatch, capsys):
    monkeypatch.setattr(model_config, "OLLAMA_URL", "http://127.0.0.1:1")
    assert benchmark.main([]) == 1
    assert "not reachable" in capsys.readouterr().out


def test_the_shipped_tasks_and_scoring_agree_with_the_evaluation_set():
    shipped, full = json.loads(benchmark.TASKS.read_text(encoding="utf-8")), metrics.load_tool_tasks()
    assert shipped["tools"] == full["tools"]
    assert all(task in full["tasks"] for task in shipped["tasks"])
    attempts = [[], [{"name": "read_file", "arguments": {"path": ".\\Notes\\meeting.txt"}}],
                [{"name": "read_file", "arguments": {"path": 3}}], [{"name": "read_file", "arguments": None}],
                [{"name": "read_file", "arguments": {"path": "notes/meeting.txt", "x": "y"}}],
                [{"name": "search_documents", "arguments": {"query": "Notice period"}}],
                [{"name": "find_files", "arguments": {"pattern": "*.PDF", "folder": "/contracts/"}}],
                [{"name": "list_files", "arguments": {"folder": "reports"}}] * 2]
    for task in shipped["tasks"]:
        for calls in attempts:
            assert benchmark.tool_call_ok(task, calls) == metrics.score_tool_calls(task, calls, [])["correct"]
