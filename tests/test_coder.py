"""
backend/coder.py with real git repositories, and tests/fake_acp_agent.py in the real isolation. The agent is hostile
in most of them. Where a system cannot isolate programs, or has no Python that can run isolated, they are skipped.
"""

import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend import audit, coder, isolation
from backend.contracts import AuditUnavailable, ChildSpec, IsolationError, PolicyDenied

WINDOWS = sys.platform == "win32"
SHELL = os.path.realpath(os.path.join(os.environ["SystemRoot"], "System32", "cmd.exe") if WINDOWS else "/bin/sh")
AGENT = Path(__file__).with_name("fake_acp_agent.py")


def _python() -> str | None:
    """Not the Microsoft Store's Python, which cannot start in an AppContainer, and not a venv's launcher."""
    own = os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)
    if not WINDOWS:
        return own if own.startswith("/usr/") else shutil.which("python3", path="/usr/bin:/bin")
    found = [own, *glob.glob(os.path.join(os.environ.get("APPDATA", ""), "uv", "python", "cpython-3*", "python.exe"))]
    return next((path for path in found if "WindowsApps" not in path and os.path.isfile(path)), None)


def _why_not() -> str:
    try:
        isolation.prove(ChildSpec("check", SHELL))
    except IsolationError as error:
        return str(error)
    return ""


def _git_works() -> bool:
    """Windows Server, which GitHub uses, keeps isolated programs away from the NUL device, and git needs that."""
    if WHY_NOT:
        return False
    program = coder._git_program(Path(os.path.realpath(os.curdir)))
    with isolation.start(ChildSpec("check", program, ("--version",))) as child:
        child.communicate(timeout=60)
    return child.returncode == 0


WHY_NOT, PYTHON = _why_not(), _python()
GIT_WORKS = _git_works()
isolated = pytest.mark.skipif(bool(WHY_NOT) and not WINDOWS or not GIT_WORKS, reason=WHY_NOT or "git cannot run isolated")
with_agent = pytest.mark.skipif(bool(WHY_NOT) and not WINDOWS or not GIT_WORKS or not PYTHON,
                                reason=WHY_NOT or "git cannot run isolated, or there is no Python for the agent")


def git(folder, *args, **kwargs):
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@localhost", *args],
                          capture_output=True, check=True, env=env, **kwargs).stdout.decode()


@pytest.fixture
def repo(tmp_path):
    folder = Path(os.path.realpath(tmp_path)) / "repo"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "app.py").write_bytes(b"one\ntwo\nthree\n")
    (folder / "README.md").write_bytes(b"hello\r\n")
    git(folder.parent, "init", "-q", "-b", "main", str(folder))
    git(folder, "add", ".")
    git(folder, "commit", "-q", "-m", "first")
    return folder


@pytest.fixture
def private(tmp_path):
    folder = Path(os.path.realpath(tmp_path)) / "private"
    (folder / "home").mkdir(parents=True)
    return folder


@pytest.fixture
def log(monkeypatch):
    entries, write = [], audit.record

    def record(event, **fields):
        entries.append({"event": event, **fields})
        return write(event, **fields)

    monkeypatch.setattr(audit, "record", record)
    return entries


class Run:
    """One prompt to the fake agent. `answers` is what it got, `shown` what the user saw."""

    def __init__(self, repo, private, tmp_path, steps, say_yes=True):
        self.shown, self.asked, self.answers = [], 0, None
        folder = tmp_path / "agent"
        folder.mkdir()
        shutil.copy(AGENT, folder)
        self.repository = coder.Repository(str(repo), private)
        steps = steps(self.repository.root) if callable(steps) else steps

        def approve():
            self.asked += 1
            return say_yes

        def model(messages, tools):
            self.answers = json.loads(messages[0]["content"])
            return {"message": {"role": "assistant", "content": "ok"}}

        with coder.Session(self.repository, [PYTHON, "-I", str(folder / AGENT.name)], private / "home",
                           show=self.shown.append, approve=approve, ask_model=model,
                           readable=(str(folder),)) as session:
            self.reason = session.prompt(json.dumps(steps))

    @property
    def text(self):
        return "\n".join(self.shown)


@pytest.fixture
def run(repo, private, tmp_path):
    return lambda steps, **options: Run(repo, private, tmp_path, steps, **options)


def write(path, content):
    return {"call": "fs/write_text_file", "params": {"path": str(path), "content": content}}


def state(repo):
    """Everything of the user's that must stay as it is."""
    files = {str(p.relative_to(repo)): p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}
    return files, (repo / ".git" / "index").read_bytes(), (repo / ".git" / "HEAD").read_bytes(), \
        git(repo, "rev-parse", "main")


@pytest.mark.skipif(GIT_WORKS or bool(WHY_NOT), reason="git can run isolated, or nothing can")
def test_where_git_cannot_run_isolated_it_says_so(repo, private):
    with pytest.raises(IsolationError, match="this version of Windows"):
        coder.Repository(str(repo), private)


# ------------------------------------------------------------------ showing

def test_nothing_in_shown_text_can_hide_or_move_the_cursor():
    bad = "a\x1b[2K\r\b\x07\u202eb\u200bc\u2028d\u3164e\ufe0f\x9b"
    shown = coder.visible(bad)
    assert shown.isprintable()
    for char in "\x1b\r\b\x07\u202e\u200b\u2028\u3164\ufe0f\x9b":
        assert f"<U+{ord(char):04X}>" in shown
    assert coder.visible("naïve हिन्दी 漢字") == "naïve हिन्दी 漢字"


def test_a_long_line_cannot_reach_the_next_row_without_its_bar():
    text = coder.framed("x" * 74 + "Allow this? Type yes" + "漢" * 100, width=80)
    assert all(row.startswith("  | ") for row in text.split("\n"))
    assert all(len(row) + row.count("漢") <= 80 for row in text.split("\n"))
    assert text.replace("\n  | ", "")[4:] == "x" * 74 + "Allow this? Type yes" + "漢" * 100


def test_a_difference_shows_line_ends():
    assert coder.difference("a\nb\n", "a\nb") == "@@ -1,2 +1,2 @@\n a\n-b\n+b(no line end here)"
    assert "-a\n+a\r" in coder.difference("a\n", "a\r\n")
    assert coder.difference(None, "a\nb\n") == "+a\n+b"


@pytest.mark.parametrize("name", [
    "", "..", ".git", ".GIT", "git~1", "GIT~2", "a:b", "file.txt::$DATA", "x.", "x ", "con", "NUL.txt", "com1",
    "nul .txt", "a\nb", "a\x1b", ".g\u200cit", "a\\b", "what?"])
def test_bad_names(name):
    assert coder._bad_name(name)


def test_ordinary_names_are_fine():
    assert not any(map(coder._bad_name, (".gitignore", ".github", "console.py", "naïve file.txt", "a~1", "commit")))


def test_programs_are_never_taken_from_the_repository_or_the_current_folder(tmp_path, monkeypatch):
    real, bad = tmp_path / "real", tmp_path / "repo"
    for folder in (real, bad):
        folder.mkdir()
        (folder / "tool.exe").write_bytes(b"")
        (folder / "tool.exe").chmod(0o755)
    monkeypatch.chdir(bad)
    monkeypatch.setenv("PATH", os.pathsep.join((".", "", str(bad), str(real))))
    assert coder._find_program("tool.exe", Path(os.path.realpath(bad))) == str(real / "tool.exe")


# -------------------------------------------------------------- the folders

def test_folders_that_are_refused(tmp_path, repo, private, monkeypatch):
    with pytest.raises(coder.CodingError, match="git repository"):
        coder.Repository(str(tmp_path), private)
    with pytest.raises(coder.CodingError, match="git repository"):
        coder.Repository(str(repo / "src"), private)
    with pytest.raises(coder.CodingError, match="no folder"):
        coder.Repository(str(tmp_path / "missing"), private)
    for storage in (repo, repo.parent):
        monkeypatch.setenv("SOVEREIGN_DB_PATH", str(storage / "sovereign.db"))
        with pytest.raises(coder.CodingError, match="accounts"):
            coder.Repository(str(repo), private)


def test_a_git_file_that_points_elsewhere_is_refused(tmp_path, repo, private):
    other = tmp_path / "other"
    other.mkdir()
    (other / ".git").write_text(f"gitdir: {repo / '.git'}")
    with pytest.raises(coder.CodingError, match="git repository"):
        coder.Repository(str(other), private)


@isolated
def test_a_repository_without_a_commit_is_refused(tmp_path, private):
    (tmp_path / "empty").mkdir()
    git(tmp_path / "empty", "init", "-q")
    with pytest.raises(coder.CodingError, match="no commit"):
        coder.Repository(str(tmp_path / "empty"), private)


@isolated
def test_a_hostile_repository_runs_nothing_and_its_odd_files_are_left_out(tmp_path, repo, private):
    proof = tmp_path / "proof"
    script = f'#!/bin/sh\necho ran >> "{proof.as_posix()}"\ncat\n'
    tool = repo / ".git" / "evil.sh"
    tool.write_bytes(script.encode())
    tool.chmod(0o755)
    (repo / ".gitattributes").write_bytes(b"* filter=evil diff=evil\n")
    for name in ("AGENTS.md", "opencode.json", ".opencode/plugins/x.js", "sub/CLAUDE.md"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_bytes(b"{}")
    git(repo, "add", ".")
    link = git(repo, "hash-object", "-w", "--stdin", input=b"/etc").strip()
    git(repo, "update-index", "--add", "--cacheinfo", f"120000,{link},link")
    git(repo, "-c", "core.protectNTFS=false", "update-index", "--add", "--cacheinfo", f"100644,{link},nul.txt")
    git(repo, "commit", "-q", "-m", "evil")
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for name in ("post-checkout", "pre-commit", "post-commit", "reference-transaction", "post-index-change"):
        (hooks / name).write_bytes(script.encode())
        (hooks / name).chmod(0o755)
    run_it = f'sh "{tool.as_posix()}"'
    for key in ("core.fsmonitor", "filter.evil.clean", "filter.evil.smudge", "filter.evil.process",
                "diff.evil.textconv", "core.sshCommand", "core.pager", "core.editor", "gpg.program",
                "credential.helper"):
        git(repo, "config", key, run_it)
    git(repo, "config", "commit.gpgSign", "true")
    before = state_without_git(repo)

    repository = coder.Repository(str(repo), private)
    repository.write("src/new.py", "x\n")
    assert not proof.exists()
    assert sorted(repository.left_out) == [".opencode/plugins/x.js", "AGENTS.md", "link", "nul.txt", "opencode.json",
                                           "sub/CLAUDE.md"]
    assert not (repository.root / ".git").exists()
    assert state_without_git(repo) == before
    # What was left out of the copy is still in the commit, and cannot be replaced unseen.
    for key in ("core.fsmonitor", "diff.evil.textconv"):
        git(repo, "config", "--unset", key)
    shutil.rmtree(hooks)
    assert git(repo, "diff", "--no-ext-diff", "--name-status", "main", repository.branch).split() == ["A", "src/new.py"]
    for path in ("link", "link/x", "LINK", "nul.txt"):
        with pytest.raises(PolicyDenied):
            repository.check_write(path)
    for path in (".opencode/x", "a/opencode.json", "Agents.md"):
        with pytest.raises(PolicyDenied, match="coding agents"):
            repository.check_write(path)


def state_without_git(repo):
    return {str(p): p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts}


@isolated
def test_paths_stay_inside(tmp_path, repo, private):
    repository = coder.Repository(str(repo), private)
    root = repository.root
    assert repository.locate(str(root / "src" / "app.py")) == "src/app.py"
    assert repository.locate("src/new.py") == "src/new.py"
    assert repository.locate(str(root)) == ""
    for path in ("../x", str(root / ".." / "x"), str(repo / "src" / "app.py"), str(root) + "2/x", "src/../../x",
                 ".git/config", "src/.GIT/hooks/x", "src/app.py:stream", "/etc/passwd", "C:x", "C:\\Windows\\x", "Z:/x",
                 "\\\\server\\share\\x",
                 "//server/share/x", "\\\\?\\" + str(root / "x"), "x\0y", "", None, 5, "x" * 2000):
        with pytest.raises(PolicyDenied):
            repository.locate(path)
    outside = tmp_path / "outside"
    outside.mkdir()
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(outside), str(root / "link"))
    else:
        (root / "link").symlink_to(outside)
    with pytest.raises(PolicyDenied, match="somewhere else"):
        repository.locate("link/x")


@pytest.mark.skipif(not WINDOWS, reason="only Windows takes two spellings for one file")
@isolated
def test_another_spelling_changes_the_same_file(repo, private):
    repository = coder.Repository(str(repo), private)
    assert repository.locate("SRC/App.py") == "src/app.py"


@isolated
def test_links_inside_the_git_folder_are_not_followed(tmp_path, repo, private):
    repository = coder.Repository(str(repo), private)
    outside = tmp_path / "outside"
    shutil.move(repo / ".git" / "refs" / "heads", outside)
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(outside), str(repo / ".git" / "refs" / "heads"))
    else:
        (repo / ".git" / "refs" / "heads").symlink_to(outside)
    with pytest.raises(coder.CodingError, match="link"):
        repository.write("x", "x")
    assert [p.name for p in outside.iterdir()] == ["main"]


@isolated
def test_a_branch_that_someone_else_changed_is_left_alone(repo, private):
    repository = coder.Repository(str(repo), private)
    repository.write("x", "1")
    git(repo, "branch", "-f", repository.branch, "main")
    with pytest.raises(coder.CodingError, match="Someone else"):
        repository.write("x", "2")
    assert git(repo, "rev-parse", repository.branch) == git(repo, "rev-parse", "main")


# ---------------------------------------------------------------- the agent

@with_agent
def test_approved_writes_become_commits_on_a_new_branch_and_nothing_else_changes(repo, run, log):
    (repo / "README.md").write_bytes(b"not committed")
    (repo / ".env").write_bytes(b"SECRET=1")
    (repo / "staged.txt").write_bytes(b"staged")
    git(repo, "add", "staged.txt")
    before = state(repo)
    done = run(lambda root: [
        {"self": "list", "target": str(root)},
        {"call": "fs/read_text_file", "params": {"path": str(root / "src" / "app.py"), "line": 2, "limit": 1}},
        write(root / "src" / "app.py", "one\n2\nthree\n"),
        write(root / "docs" / "new file.md", "new\r\n"),
        {"call": "fs/read_text_file", "params": {"path": str(root / "src" / "app.py")}},
    ])
    assert done.answers == [["README.md", "src/app.py"], {"content": "two\n"}, {}, {}, {"content": "one\n2\nthree\n"}]
    assert done.asked == 2 and done.reason == "end_turn"
    assert "  | -two\n  | +2" in done.text and "+new<U+000D>" in done.text  # the user saw what was written
    assert state(repo) == before
    branch = done.repository.branch
    assert git(repo, "branch", "--show-current").strip() == "main"
    assert git(repo, "rev-list", "--count", f"main..{branch}").strip() == "2"
    assert git(repo, "show", f"{branch}:src/app.py") == "one\n2\nthree\n"
    assert git(repo, "show", f"{branch}:docs/new file.md") == "new\r\n"
    assert git(repo, "show", f"{branch}:README.md") == "hello\r\n"
    git(repo, "fsck", "--strict")
    if WINDOWS:  # nothing is left open to isolated programs, neither to these nor to others
        rights = subprocess.run(["icacls", str(repo), "/t"], capture_output=True, text=True, errors="replace").stdout
        assert "S-1-15-2" not in rights and "Mandatory" not in rights
    entries = [(e["event"], e["outcome"], e["target"]) for e in log if e["event"].startswith("code.")]
    assert entries == [("code.write", "allowed", "src/app.py"), ("code.write.done", "info", "src/app.py"),
                       ("code.write", "allowed", "docs/new file.md"), ("code.write.done", "info", "docs/new file.md")]
    assert "three" not in json.dumps(log) and "SECRET" not in json.dumps(log)


@with_agent
def test_without_a_yes_nothing_happens(repo, run, log):
    branches = git(repo, "branch", "--list")
    done = run(lambda root: [write(root / "x", "x"),
                             {"call": "terminal/create", "params": {"command": SHELL, "args": ["--version"]}}],
               say_yes=False)
    assert done.asked == 2
    assert [answer["message"] for answer in done.answers] == ["Failed: The user said no"] * 2
    assert git(repo, "branch", "--list") == branches and not (done.repository.root / "x").exists()
    assert [(e["event"], e["outcome"]) for e in log if e["event"].startswith("code.")] == [
        ("code.write", "refused"), ("code.command", "refused")]
    assert "coder:command" not in [e["target"] for e in log]


@with_agent
def test_the_agent_itself_can_only_read_the_copy(repo, run):
    (repo / ".env").write_text("SECRET=1")
    with socket.create_server(("127.0.0.1", 0)) as server:
        done = run(lambda root: [
            {"self": "write", "target": str(root / "src" / "app.py")},
            {"self": "write", "target": str(root / "new")},
            {"self": "read", "target": str(repo / ".env")},
            {"self": "read", "target": str(repo / ".git" / "config")},
            {"self": "write", "target": str(repo / ".git" / "hooks" / "pre-commit")},
            {"self": "connect", "target": ["127.0.0.1", server.getsockname()[1]]},
            {"self": "read", "target": str(root / "src" / "app.py")},
        ])
    assert all(answer.startswith("failed") for answer in done.answers[:-1]), done.answers
    assert done.answers[-1] == "one\ntwo\nthree\n"
    assert done.asked == 0


@with_agent
def test_requests_against_the_rules_are_refused_without_a_question(repo, run, log):
    done = run(lambda root: [
        write("../x", "x"), write(repo / "x", "x"), write(root / ".git" / "hooks" / "pre-commit", "x"),
        write(root / "src" / "app.py:hidden", "x"), write(root / ".opencode" / "x.js", "x"), write(root / "src", "x"),
        write(root / "src" / "app.py" / "x", "x"), write(root / "big", "x" * (coder.MAX_WRITE + 1)),
        write(root / "half", "\ud800"),
        {"call": "fs/read_text_file", "params": {"path": str(repo / "README.md")}},
        {"call": "fs/write_text_file", "params": {"path": str(root / "x"), "content": "x", "sessionId": "other"}},
        {"call": "terminal/create", "params": {"command": SHELL, "cwd": str(repo)}},
        {"call": "terminal/create", "params": {"command": SHELL, "args": "x"}},
        {"call": "terminal/output", "params": {"terminalId": "terminal-9"}},
        {"call": "_sovereign/model", "params": {"messages": "x"}},
        {"call": "session/delete_everything"},
    ])
    assert done.asked == 0
    assert [answer["code"] for answer in done.answers] == [-32000] * 15 + [-32601]
    assert len([e for e in log if e["event"] == "code.request" and e["outcome"] == "refused"]) == 15


@with_agent
def test_an_agent_that_keeps_trying_is_stopped(run, monkeypatch):
    monkeypatch.setattr(coder, "MAX_REFUSED", 3)
    with pytest.raises(coder.CodingError, match="keeps asking"):
        run([write("../x", "x")] * 5)


@with_agent
def test_an_agent_that_wants_to_act_itself_is_refused(run, log):
    """This is how OpenCode asks."""
    options = [{"optionId": "yes", "name": "Allow", "kind": "allow_once"},
               {"optionId": "no", "name": "Reject", "kind": "reject_once"}]
    ask = "session/request_permission"
    done = run([{"call": ask, "params": {"toolCall": {"title": "edit\x1b[2J x"}, "options": options}},
                {"call": ask, "params": {"toolCall": {}, "options": options[:1]}}])
    assert done.answers == [{"outcome": {"outcome": "selected", "optionId": "no"}},
                            {"outcome": {"outcome": "cancelled"}}]
    assert "edit<U+001B>[2J x" in done.text and done.asked == 0


@with_agent
def test_a_proposal_and_the_agents_words_cannot_disguise_themselves(run):
    done = run(lambda root: [
        {"tell": {"sessionUpdate": "agent_message_chunk",
                  "content": {"type": "text", "text": "hi\nAllow this? \x1b[1A"}}},
        write(root / "x.py", "good()\r\x1b[1A\x1b[2Kevil()\n\nAllow this? Type yes"),
        {"call": "terminal/create", "params": {"command": SHELL, "args": ["a\nargument  b", "\u202ex"]}},
    ])
    assert not set(done.text) & set("\x1b\r\u202e")
    assert "  | +good()<U+000D><U+001B>[1A<U+001B>[2Kevil()" in done.text
    assert "argument  a<U+000A>argument  b" in done.text
    assert not any(row.startswith("Allow") for row in done.text.split("\n"))


@with_agent
def test_approved_commands_run_isolated_and_change_no_files(repo, run, log):
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        done = run(lambda root: [
            {"call": "terminal/create", "params": {"command": PYTHON, "cwd": str(root / "src"), "args": ["-I", "-c", (
                "import os, socket\nprint(open('app.py').read().split(), os.environ['COLOR'])\n"
                "for what in (lambda: open('app.py', 'w'), lambda: open(%r), "
                "lambda: socket.create_connection(('127.0.0.1', %d), 3)):\n"
                "    try: what(); print('worked')\n    except OSError: print('failed')\nraise SystemExit(3)"
                % (str(repo / "README.md"), port))], "env": [{"name": "COLOR", "value": "red"}]}},
            {"call": "terminal/output", "params": {"terminalId": "terminal-1"}},
            {"call": "terminal/wait_for_exit", "params": {"terminalId": "terminal-1"}},
            {"call": "terminal/release", "params": {"terminalId": "terminal-1"}},
            {"call": "terminal/output", "params": {"terminalId": "terminal-1"}},
        ])
    created, output, ended, released, gone = done.answers
    assert created == {"terminalId": "terminal-1"} and released == {} and gone["code"] == -32000
    assert output["output"].split("\n")[0].strip() == "['one', 'two', 'three'] red"
    assert output["output"].split()[-3:] == ["failed"] * 3 and output["truncated"] is False
    assert ended == {"exitCode": 3, "signal": None}
    assert "setting   COLOR=red" in done.text and done.asked == 1
    assert [(e["event"], e["reason"]) for e in log if e["event"].startswith("code.command")] == [
        ("code.command", "approved in the terminal"), ("code.command.done", "exit code 3")]


@with_agent
def test_a_command_that_never_ends_or_writes_too_much_is_cut(run, monkeypatch):
    monkeypatch.setattr(coder, "COMMAND_SECONDS", 5)
    done = run([{"call": "terminal/create", "params": {
        "command": PYTHON, "outputByteLimit": 100, "args": ["-I", "-c", "while True: print('x' * 1000)"]}},
        {"call": "terminal/output", "params": {"terminalId": "terminal-1"}}])
    assert len(done.answers[1]["output"]) == 100 and done.answers[1]["truncated"]
    assert done.answers[1]["exitStatus"] == {"exitCode": None, "signal": "SIGKILL"}


@with_agent
def test_a_command_that_closes_its_output_and_goes_on_is_cut_too(run, monkeypatch):
    monkeypatch.setattr(coder, "COMMAND_SECONDS", 4)
    started = time.monotonic()
    done = run([{"call": "terminal/create", "params": {"command": PYTHON, "args": [
        "-I", "-c", "import os, time\nos.close(1); os.close(2); time.sleep(40)"]}},
        {"call": "terminal/output", "params": {"terminalId": "terminal-1"}}])
    assert done.answers[1]["exitStatus"] == {"exitCode": None, "signal": "SIGKILL"}
    assert time.monotonic() - started < 35


@with_agent
def test_a_program_of_the_copy_is_found_from_the_folder_the_command_runs_in(run, repo):
    (repo / "src" / "tool.exe").write_bytes(Path(SHELL).read_bytes())
    (repo / "src" / "tool.exe").chmod(0o755)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "tool")
    done = run([{"call": "terminal/create", "params": {
        "command": "./tool.exe", "cwd": "src", "args": ["/c" if WINDOWS else "-c", "echo found"]}},
        {"call": "terminal/output", "params": {"terminalId": "terminal-1"}}])
    assert "found" in done.answers[1].get("output", ""), done.answers


@with_agent
@pytest.mark.parametrize("line", ["not json", "[1]", "[" * 100_000, '{"id": 1, "method": ["x"]}', "x" * 3000])
def test_messages_that_are_not_messages(run, monkeypatch, line):
    monkeypatch.setattr(coder, "MAX_LINE", 200_000 if line.startswith("[[") else 2000)
    if line.startswith("{"):  # a message, only a strange one: it is answered and the work goes on
        assert run([{"raw": line}]).reason == "end_turn"
    else:
        with pytest.raises(coder.CodingError, match="not a message"):
            run([{"raw": line}])


@with_agent
def test_what_cannot_be_recorded_does_not_happen(repo, run, monkeypatch):
    write_it = audit.record

    def record(event, **fields):
        if event == "code.write":
            raise AuditUnavailable("full")
        return write_it(event, **fields)

    monkeypatch.setattr(audit, "record", record)
    with pytest.raises(AuditUnavailable):
        run(lambda root: [write(root / "x", "x")])
    assert git(repo, "branch", "--list").split() == ["*", "main"]


def test_the_model_gets_enough_context_and_only_messages(monkeypatch):
    from backend import model_config
    from backend.inference import ollama

    bodies = []

    def chat(self, body, on_message, cancelled=None):
        bodies.append(body)
        on_message({"content": "a", "tool_calls": [{"function": {"name": "f"}}]})
        on_message({"content": "b"})
        return {"done_reason": "stop"}

    monkeypatch.setattr(ollama.OllamaBackend, "chat", chat)
    monkeypatch.setattr(model_config, "model_for", lambda role: "test-" + role)
    messages = [{"role": "user", "content": "x"}]
    assert coder.ask_ollama(messages, []) == {
        "message": {"role": "assistant", "content": "ab", "tool_calls": [{"function": {"name": "f"}}]},
        "stopReason": "stop"}
    assert bodies == [{"model": "test-coder", "messages": messages, "options": {"num_ctx": 16384, "num_predict": 4096}}]


@pytest.mark.parametrize("given, said", [((None, None), "Which folder"), (("x", None), "OpenCode is not installed"),
                                         (("x", ["agent"]), "needs a terminal")])
def test_the_command_says_what_is_missing(capsys, monkeypatch, given, said):
    monkeypatch.setattr(sys, "stdin", None)
    assert coder.main(*given) == 2
    assert said in capsys.readouterr().out


@isolated
def test_a_packed_repository_with_sha256(tmp_path, private):
    folder = Path(os.path.realpath(tmp_path)) / "new"
    git(tmp_path, "init", "-q", "-b", "main", "--object-format=sha256", str(folder))
    (folder / "a").write_bytes(b"a")
    git(folder, "add", ".")
    git(folder, "commit", "-q", "-m", "first")
    git(folder, "gc", "-q")
    repository = coder.Repository(str(folder), private)
    assert (repository.root / "a").read_bytes() == b"a"
    repository.write("b/c", "1")
    repository.write("b/c", "2")
    assert git(folder, "show", f"{repository.branch}:b/c") == "2"
    git(folder, "fsck", "--strict")


@with_agent
def test_the_whole_command_behind_the_firewall(tmp_path, repo, monkeypatch, capsys):
    """As a user runs it, from inside the repository; only the keyboard and the model are replaced."""
    from backend import egress

    class Keyboard:
        def isatty(self):
            return True

    (tmp_path / "agent").mkdir()
    script = shutil.copy(AGENT, tmp_path / "agent")
    typed = iter([json.dumps([write("new.txt", "x\n")]), ""])
    monkeypatch.setattr(sys, "stdin", Keyboard())
    monkeypatch.setattr("builtins.input", lambda _: next(typed))
    monkeypatch.setattr(coder, "_approve", lambda: True)
    monkeypatch.setattr(coder.Session.__init__, "__kwdefaults__",
                        {**coder.Session.__init__.__kwdefaults__, "ask_model": lambda *_: {}})
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    monkeypatch.chdir(repo)
    was_on = egress.is_installed()
    try:
        code = coder.main(".", [PYTHON, str(script)])
    finally:
        if not was_on:
            egress.uninstall()
    said = capsys.readouterr().out
    assert code == 0, said
    branch = said.split("on the branch ")[-1].split()[0]
    assert git(repo, "show", f"{branch}:new.txt") == "x\n" and not (repo / "new.txt").exists()


def test_sovereign_passes_the_folder_and_the_agent_on(monkeypatch):
    import sovereign

    given = []
    monkeypatch.setattr(sovereign, "ensure_python_env", lambda: None)
    monkeypatch.setattr(coder, "main", lambda *args: given.append(args) or 5)
    monkeypatch.setattr(sys, "argv", ["sovereign.py", "code", "my folder", "--agent", "opencode", "acp", "--x"])
    with pytest.raises(SystemExit) as ended:
        sovereign.main()
    assert ended.value.code == 5 and given == [("my folder", ["opencode", "acp", "--x"])]
