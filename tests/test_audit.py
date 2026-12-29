"""The audit log: every entry chained to the one before, across threads, processes, files and power cuts."""

import errno
import json
import os
import subprocess
import sys
import threading

import pytest

from backend import audit
from backend.contracts import AuditUnavailable


@pytest.fixture
def log(tmp_path, monkeypatch):
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(tmp_path / "test.db"))
    return tmp_path / "audit.jsonl"


def write(count=1, **extra):
    return [audit.record("tool.call", actor="ana", outcome="allowed", target=f"t{n}", **extra) for n in range(count)]


def lines(log):
    return log.read_bytes().splitlines(keepends=True)


def forge(line, **changes):
    """An edited entry whose own hash was recalculated."""
    entry = {**json.loads(line), **changes}
    entry["hash"] = audit._hash(entry)
    return audit._canonical(entry) + b"\n"


def assert_bad(seq):
    result = audit.verify()
    assert (result.ok, result.first_bad) == (False, seq)


# --------------------------------------------------------------- the contract

def test_an_entry_has_the_promised_fields_and_chain(log):
    first = audit.record("tool.call", actor="ana", outcome="refused", target="read_file", reason="no", details={"n": 1})
    second = audit.record("auth.sign_in", actor="bo", outcome="info")
    assert set(first) == audit.FIELDS
    assert (first["seq"], second["seq"], second["prev"]) == (1, 2, first["hash"])
    assert first["at"].endswith("+00:00") and str(os.getpid()) in first["process"]
    assert (second["target"], second["reason"], second["details"]) == ("", "", {})
    assert audit.path() == log
    assert [json.loads(line) for line in lines(log)] == [first, second] == audit.read()
    assert audit.verify() == audit.Verification(True, 2, None)


def test_an_empty_log_is_fine_and_reading_creates_no_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("SOVEREIGN_DB_PATH", str(tmp_path / "new" / "test.db"))
    assert audit.read() == [] and audit.verify() == audit.Verification(True, 0, None)
    assert not (tmp_path / "new").exists()
    write()
    assert audit.verify().ok


def test_read_filters_and_pages(log):
    write(5)
    audit.record("child.start", actor="ana", outcome="info")
    assert [e["seq"] for e in audit.read(after=1, limit=2)] == [2, 3]
    assert [e["seq"] for e in audit.read(event="child.start")] == [6]


def test_odd_values_survive_and_wrong_ones_are_not_written(log):
    # Number keys sort differently once they are text, and \udc80 is how Linux shows a file name that is not UTF-8.
    entry = audit.record("tool.call", actor="Zoë", outcome="info", target="a\udc80\nb\u2028",
                         details={9: (1, 2), 10: 0.1})
    assert audit.read() == [entry] and audit.verify().ok
    for bad in ({"outcome": "maybe"}, {"outcome": "info", "details": {"x": object()}},
                {"outcome": "info", "details": {"x": float("nan")}}):
        with pytest.raises((TypeError, ValueError)):
            audit.record("tool.call", actor="ana", **bad)
    assert audit.verify() == audit.Verification(True, 1, None)


# ------------------------------------------------------------------ tampering

@pytest.mark.parametrize("change, bad", [
    (lambda ls: [ls[0], ls[1].replace(b'"t1"', b'"tX"'), *ls[2:]], 2),  # edited
    (lambda ls: [ls[0], forge(ls[1], target="tX"), *ls[2:]], 3),  # edited, hash recalculated
    (lambda ls: [ls[0], ls[1].replace(b'{', b'{"actor":"eve",', 1), *ls[2:]], 2),  # a second key of the same name
    (lambda ls: [ls[0], *ls[2:]], 2),  # removed
    (lambda ls: ls[1:], 1),  # removed at the start
    (lambda ls: [ls[0], ls[2], ls[1], *ls[3:]], 2),  # another order
    (lambda ls: [*ls[:2], ls[1], *ls[2:]], 3),  # doubled
    (lambda ls: [ls[0], b"garbage\n", *ls[2:]], 2),
    (lambda ls: [ls[0], b"[" * 100_000 + b"\n", *ls[2:]], 2),
    (lambda ls: ls[:3], 4),  # cut off at the end: only audit.head shows this
    (lambda ls: [*ls[:4], forge(ls[4], target="tX")], 5),  # last entry replaced: also only audit.head
    (lambda ls: [], 1),
])
def test_tampering_is_found_and_stays_visible_after_the_next_entry(log, change, bad):
    write(5)
    log.write_bytes(b"".join(change(lines(log))))
    assert_bad(bad)
    entry, = write()
    assert entry["seq"] == 6
    after = audit.verify()
    assert not after.ok and after.first_bad in (bad, 6)  # 6: its `prev` still names the entry that was replaced


def test_a_rewritten_end_cannot_get_ahead_of_the_head_file(log):
    write(4)
    kept = lines(log)[:2]
    for seq in range(3, 7):  # entries 3 to 6, correctly chained to each other but not to audit.head
        previous = json.loads(kept[-1])
        kept.append(forge(kept[-1], seq=seq, prev=previous["hash"], target="forged"))
    log.write_bytes(b"".join(kept))
    assert_bad(4)
    write()
    assert not audit.verify().ok


@pytest.mark.parametrize("content", [None, b"", b'{"seq": 3, "ha', b"[]", b'{"seq": "3", "hash": "x"}'])
def test_a_lost_head_file_is_reported_and_leaves_a_note(log, content):
    write(3)
    head = log.with_name("audit.head")
    head.unlink() if content is None else head.write_bytes(content)
    assert_bad(4)
    entry, = write()
    assert (entry["seq"], entry["event"]) == (5, "tool.call")
    assert audit.read(after=3)[0]["event"] == "audit.head_lost"
    assert audit.verify().ok


# ----------------------------------------------------------------- power cuts

@pytest.mark.parametrize("complete", [0, 2])
def test_half_a_line_is_kept_reported_and_the_chain_goes_on(log, complete):
    write(complete)
    half = b'{"actor":"ana","at":"2026-'
    with log.open("ab") as file:
        file.write(half)
    assert_bad(complete + 1)
    write(2)
    assert lines(log)[complete] == half + b"\n"
    assert [e["seq"] for e in audit.read()] == list(range(1, complete + 3))
    assert_bad(complete + 1)
    numbers = [(e["seq"], e["prev"]) for e in audit.read()]
    assert numbers[complete][1] == (audit.read()[complete - 1]["hash"] if complete else audit.START[1])


def test_a_cut_between_the_entries_and_the_head_file_loses_nothing(log):
    write(2)
    head = log.with_name("audit.head")
    before = head.read_bytes()
    audit.record_many([{"event": "tool.call", "actor": "ana", "outcome": "info"}] * 3)
    head.write_bytes(before)
    assert audit.verify().ok
    assert write()[0]["seq"] == 6
    assert audit.verify() == audit.Verification(True, 6, None)


@pytest.mark.parametrize("fails", ["write", "fsync", "head"])
def test_a_full_disk_raises_and_leaves_the_log_clean(log, monkeypatch, fails):
    write(2)
    real_write = os.write

    def full(*_):
        raise OSError(errno.ENOSPC, "disk full")

    with monkeypatch.context() as patch:
        if fails == "write":
            patch.setattr(os, "write", lambda fd, data: real_write(fd, data[:10]))
        else:
            patch.setattr(*{"fsync": (os, "fsync"), "head": (audit, "_write_head")}[fails], full)
        with pytest.raises(AuditUnavailable):
            write()
    assert audit.verify() == audit.Verification(True, 2, None)
    assert write()[0]["seq"] == 3
    assert audit.verify().ok


# --------------------------------------------------------------------- growth

def test_the_chain_goes_on_across_files(log, monkeypatch):
    monkeypatch.setattr(audit, "MAX_SEGMENT_BYTES", 1000)
    write(30)
    names = sorted(p.name for p in log.parent.glob("audit.0*.jsonl"))
    assert len(names) > 3 and names[0] == "audit.000001.jsonl"
    assert [e["seq"] for e in audit.read()] == list(range(1, 31))
    assert audit.verify() == audit.Verification(True, 30, None)

    log.rename(log.with_name("audit.000099.jsonl"))  # a power cut right after starting a new file
    assert write()[0]["seq"] == 31
    assert audit.verify().ok

    second = log.with_name(names[1])
    first_missing = json.loads(second.read_bytes().splitlines()[0])["seq"]
    second.unlink()
    assert_bad(first_missing)


def test_reading_while_a_new_file_starts(log, monkeypatch):
    write(4)
    monkeypatch.setattr(audit, "MAX_SEGMENT_BYTES", 1)
    reader = audit.entries()
    assert next(reader)["seq"] == 1
    write(3)
    assert [e["seq"] for e in reader] == [2, 3, 4]
    write(2)
    assert log.with_name("audit.000001.jsonl").exists()
    assert audit.verify() == audit.Verification(True, 9, None)


def test_an_append_reads_only_the_end(log, monkeypatch):
    write(3, details={"long": "x" * 20_000})  # longer than one block
    monkeypatch.setattr(audit, "_open_log", lambda: pytest.fail("read the whole log"))
    assert write()[0]["seq"] == 4
    assert write()[0]["seq"] == 5


# ---------------------------------------------------------------- concurrency

def test_threads_and_processes_append_at_once(log):
    code = """
import sys, threading
from backend import audit
audit.MAX_SEGMENT_BYTES = 5000
def work(name):
    for n in range(25):
        audit.record("tool.call", actor=name, outcome="info", target=str(n))
print("ready", flush=True)
sys.stdin.readline()
threads = [threading.Thread(target=work, args=(f"{sys.argv[1]}-{t}",)) for t in range(3)]
[t.start() for t in threads]
[t.join() for t in threads]
"""
    children = [subprocess.Popen([sys.executable, "-c", code, name], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
                for name in ("one", "two")]
    for child in children:
        assert child.stdout.readline().strip() == b"ready"
    for child in children:  # start together
        child.stdin.write(b"\n")
        child.stdin.flush()
    for child in children:
        child.communicate(timeout=60)
        assert child.returncode == 0
    assert audit.verify() == audit.Verification(True, 150, None)
    for actor in {e["actor"] for e in audit.read()}:
        assert [e["target"] for e in audit.read() if e["actor"] == actor] == [str(n) for n in range(25)]
    assert len({e["process"] for e in audit.read()}) == 2


def test_a_lock_held_by_another_process_times_out(log, monkeypatch):
    write()
    code = "import sys; from pathlib import Path; from backend import audit\n" \
           "with audit.file_lock(Path(sys.argv[1])): print('held', flush=True); sys.stdin.readline()"
    child = subprocess.Popen([sys.executable, "-c", code, str(log.with_name("audit.lock"))],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert child.stdout.readline().strip() == b"held"
    monkeypatch.setattr(audit, "LOCK_SECONDS", 0.2)
    with pytest.raises(AuditUnavailable):
        write()
    child.communicate(b"\n", timeout=30)
    assert write()[0]["seq"] == 2


def test_the_same_thread_coming_back_neither_hangs_nor_breaks_the_chain(log, monkeypatch):
    write_head, calls = audit._write_head, []

    def interrupted(*args):
        if not calls:
            for outcome in ("refused", "allowed"):
                calls.append(outcome)
                with pytest.raises(AuditUnavailable):
                    audit.record("egress.test", actor="system", outcome=outcome)
            with pytest.raises(AuditUnavailable):
                audit.read()
        write_head(*args)

    monkeypatch.setattr(audit, "_write_head", interrupted)
    worker = threading.Thread(target=write, daemon=True)
    worker.start()
    worker.join(20)
    assert not worker.is_alive()
    # The refusal is written afterwards. The allowed action was stopped, so it is not in the log.
    assert [(e["event"], e["outcome"]) for e in audit.read()] == [("tool.call", "allowed"), ("egress.test", "refused")]
    assert audit.verify().ok
