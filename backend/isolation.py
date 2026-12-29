"""
Starts another program with no network at all, and talks to it over stdin and stdout.

backend/egress.py cannot see what another program does, so the operating system
has to cut it off. MCP servers, speech programs and coding agents run in here.

    process = isolation.start(ChildSpec(name="mcp:files", program=r"C:\\...\\server.exe", readable=(folder,)))

Before every start a probe runs under the same isolation. When it reaches
anything, or when that is not certain, nothing starts and IsolationError is raised.

Windows: an AppContainer without any network capability, plus a job object that
ends all its processes together. Each start gets an identity of its own. Access to
the spec's folders is granted to that identity and taken away when the program ends, or at
the next start when Sovereign itself was killed.
The program can also read what Windows opens to every app: Windows itself and
Program Files. It cannot look at the parent folders of what it was granted, so
Node.js needs --preserve-symlinks-main, and a .venv needs its base Python as readable.

Linux: its own user, network, process and mount namespaces. It sees the system's
programs and the spec's folders, and nothing else. That matters for the network
too: sockets such as /run/docker.sock are files, and would lead straight out again.
Never grant a folder with such a socket in it. /tmp is private and in memory (256 MB).

macOS has no equivalent that needs no administrator, so nothing starts there.
"""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import errno
import inspect
import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.contracts import ChildSpec, IsolationError

PUBLIC = ("1.1.1.1", 443)  # any address on the internet will do, and none is ever reached
PROBE_SECONDS = 20
_SYSTEM_FOLDERS = ("/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64")  # Linux
_POPEN_OPTIONS = {"stdin", "stdout", "stderr", "bufsize", "text", "encoding", "errors", "universal_newlines"}

_started: list[tuple[str, subprocess.Popen]] = []  # what start() started, with the name from its spec
_started_lock = threading.Lock()
_stopped = False


# ---------------------------------------------------------------- interface

def start(spec: ChildSpec, **popen) -> subprocess.Popen:
    """
    Prove the isolation, then start the program in it. stdin and stdout are pipes, stderr is dropped
    unless you ask for it: a pipe that nobody reads would stop the program when it is full.
    kill() and terminate() both end the program and everything it started.
    """
    from backend import audit

    global _started
    unknown = set(popen) - _POPEN_OPTIONS
    if unknown:  # env, creationflags, pass_fds and the like could weaken the isolation
        raise TypeError(f"isolation.start does not accept {', '.join(sorted(unknown))}")
    try:
        _refuse_if_stopped(spec)
        prove(spec)
        # Written before the start: what cannot be recorded does not run.
        audit.record("child.start", actor="server", outcome="allowed", target=spec.name,
                     reason="the probe could not reach any network", details={"program": spec.program})
        child = _launch(spec, **popen)
        with _started_lock:
            _started = [(name, other) for name, other in _started if other.poll() is None] + [(spec.name, child)]
        try:
            _refuse_if_stopped(spec)  # again: stop_all() may have looked just before this one was on the list
        except IsolationError:
            child.kill()
            child.wait()
            raise
        return child
    except IsolationError as error:
        audit.record("child.start", actor="server", outcome="refused", target=spec.name, reason=str(error),
                     details={"program": spec.program})
        raise


def running() -> list[str]:
    """The names of the programs that start() started in this process and that still run."""
    with _started_lock:
        return [name for name, child in _started if child.poll() is None]


def stopped() -> bool:
    """Whether the emergency stop is on. It is a file, so it also holds for other processes and after a restart."""
    try:
        os.lstat(_stop_file())
    except FileNotFoundError:
        return _stopped
    except OSError:  # cannot be told
        return True
    return True


def stop_all(*, actor: str) -> list[str]:
    """The emergency stop: end every program at once, and start none until allow_again(). Returns what was ended."""
    from backend import audit

    global _stopped
    _stopped = True  # before anything that can fail
    saved = True
    try:
        _stop_file().touch()
    except OSError:  # a full disk must not keep the programs alive
        saved = False
    with _started_lock:
        ended = [(name, child) for name, child in _started if child.poll() is None]
    for _, child in ended:
        child.kill()
    for _, child in ended:
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(5)
    names = [name for name, _ in ended]
    audit.record("child.stop_all", actor=actor, outcome="info", reason="emergency stop",
                 details={"ended": names, "holds after a restart": saved})
    return names


def allow_again(*, actor: str) -> None:
    """Take the emergency stop back. Nothing starts by itself."""
    from backend import audit

    global _stopped
    audit.record("child.allow_again", actor=actor, outcome="allowed", reason="the emergency stop was taken back")
    _stop_file().unlink(missing_ok=True)
    _stopped = False


def _stop_file() -> Path:
    return _notes() / "stopped"


def _refuse_if_stopped(spec: ChildSpec) -> None:
    if stopped():
        raise IsolationError(f"{spec.name} was not started: the emergency stop is on")


def prove(spec: ChildSpec) -> None:
    """
    Try to get out from under the same isolation, and raise IsolationError when that works or cannot be told.
    It runs before every start and remembers nothing, so no change of program or of the system is missed.
    """
    _check(spec)
    with socket.create_server(("127.0.0.1", 0)) as tcp, socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
        udp.bind(("127.0.0.1", 0))
        said = _probe(tcp.getsockname()[1], udp.getsockname()[1])
        # What arrived here counts, whatever the probe says about it.
        arrived = select.select([tcp, udp], [], [], 0.2)[0]
    if arrived:
        raise IsolationError(f"{spec.name} was not started: a test program in the same isolation reached this computer")
    if said != "cut off":
        raise IsolationError(f"{spec.name} was not started: the network test was not clearly refused ({said})")


def _check(spec: ChildSpec) -> None:
    from backend import audit

    if sys.platform not in ("win32", "linux"):
        raise IsolationError(f"{spec.name} was not started: programs cannot be cut off from the network on this system")
    texts = (spec.program, spec.cwd or "", *spec.args, *spec.env, *spec.env.values())
    if any("\0" in text for text in texts) or any("=" in name or not name for name in spec.env):
        raise IsolationError(f"{spec.name} was not started: its command or environment is not valid")
    if not os.path.isabs(spec.program) or not os.path.isfile(spec.program):
        raise IsolationError(f"{spec.name} was not started: there is no program {spec.program!r}")
    # Windows hands a .bat or .cmd file to cmd.exe, which reads the arguments as commands.
    if sys.platform == "win32" and not spec.program.lower().endswith(".exe"):
        raise IsolationError(f"{spec.name} was not started: only .exe programs can be isolated")
    for folder in (*_folders(spec), *([spec.cwd] if spec.cwd else [])):
        if not os.path.isabs(folder) or not os.path.isdir(folder):
            raise IsolationError(f"{spec.name} was not started: there is no folder {folder!r}")
    for folder, write in _folders(spec).items():
        real = Path(os.path.realpath(folder))
        if real == Path(real.anchor) or Path.home().resolve().is_relative_to(real):
            raise IsolationError(f"{spec.name} was not started: {folder!r} is far more than one program should see")
        if audit.path().parent.resolve().is_relative_to(real):
            raise IsolationError(f"{spec.name} was not started: {folder!r} holds Sovereign's accounts and audit log")
        if write and _is_system_folder(str(real)):
            raise IsolationError(f"{spec.name} was not started: {folder!r} belongs to the system and stays read-only")
        # Sockets in here lead out: whoever can talk to Docker or systemd can start a program with a network.
        if sys.platform == "linux" and any(real.is_relative_to(top) for top in ("/dev", "/proc", "/run", "/sys")):
            raise IsolationError(f"{spec.name} was not started: {folder!r} would lead it out again")
        if str(real).startswith("\\\\"):
            raise IsolationError(f"{spec.name} was not started: {folder!r} is on another computer")


def _folders(spec: ChildSpec) -> dict[str, bool]:
    """Every folder the program may use, and whether it may write there."""
    folders = {os.path.dirname(spec.program): False}
    folders.update(dict.fromkeys(spec.readable, False))
    folders.update(dict.fromkeys(spec.writable, True))
    return folders


def _is_system_folder(folder: str) -> bool:
    """Every isolated program can read these. They are never made writable, and their permissions never change."""
    if sys.platform == "win32":
        names = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")
        return any(Path(folder).is_relative_to(os.environ[name]) for name in names if os.environ.get(name))
    return any(Path(folder).is_relative_to(top) for top in _SYSTEM_FOLDERS)


def _launch(spec: ChildSpec, **popen) -> subprocess.Popen:
    popen = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.DEVNULL, **popen}
    return (_WindowsChild if sys.platform == "win32" else _start_linux)(spec, **popen)


def _notes() -> Path:
    """The folder for the emergency stop, and on Windows for what has to be cleaned up."""
    from backend import audit

    folder = audit.path().parent / "isolation"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _probe(tcp: int, udp: int) -> str:
    """"cut off", or what the test said instead. The ports are listeners of ours on this computer."""
    if sys.platform == "linux":
        with _start_linux(ChildSpec("probe", sys.executable), probe=(tcp, udp), stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, text=True) as child:
            return _answer(child)
    # curl.exe comes with Windows. PowerShell may not open sockets in an AppContainer. A tftp address sends UDP.
    curl = os.path.join(_system_root(), "System32", "curl.exe")
    if not os.path.isfile(curl):
        raise IsolationError(f"the network test needs {curl}, which is missing")
    urls = (f"http://127.0.0.1:{tcp}/", f"tftp://127.0.0.1:{udp}/x", "http://%s:%d/" % PUBLIC)
    with _launch(ChildSpec("probe", curl, ("-q", "-v", "-Z", "--noproxy", "*", "--max-time", "1", *urls)),
                 stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace") as child:
        said = _answer(child)
    # curl's own words for WSAEACCES, the same in every language: Windows forbids it, it is not just offline.
    if any(PUBLIC[0] in line and line.endswith("Bad access") for line in said.splitlines()):
        return "cut off"
    return said.strip()[-300:] or "no answer"


def _answer(child: subprocess.Popen) -> str:
    try:
        return child.communicate(timeout=PROBE_SECONDS)[0]
    except subprocess.TimeoutExpired:
        child.kill()
        return "timed out"


# ------------------------------------------------------------------ Windows

if sys.platform == "win32":
    from ctypes import wintypes

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _userenv = ctypes.WinDLL("userenv")
    _advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    _HANDLE_LIST, _SECURITY_CAPABILITIES, _JOB_LIST = 0x00020002, 0x00020009, 0x0002000D
    _EXTENDED_STARTUPINFO, _UNICODE_ENVIRONMENT, _NO_WINDOW = 0x00080000, 0x00000400, 0x08000000
    _KILL_ON_JOB_CLOSE, _EXTENDED_LIMITS = 0x2000, 9

    class _SecurityCapabilities(ctypes.Structure):
        _fields_ = [("sid", ctypes.c_void_p), ("capabilities", ctypes.c_void_p),
                    ("count", wintypes.DWORD), ("reserved", wintypes.DWORD)]

    class _StartupInfo(ctypes.Structure):  # STARTUPINFOEXW
        _fields_ = [("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR),
                    ("title", wintypes.LPWSTR), ("numbers", wintypes.DWORD * 7), ("flags", wintypes.DWORD),
                    ("show", wintypes.WORD), ("reserved2", wintypes.WORD), ("reserved3", ctypes.c_void_p),
                    ("stdin", wintypes.HANDLE), ("stdout", wintypes.HANDLE), ("stderr", wintypes.HANDLE),
                    ("attributes", ctypes.c_void_p)]

    class _ProcessInformation(ctypes.Structure):
        _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE),
                    ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]

    class _JobLimits(ctypes.Structure):  # JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("sizes", ctypes.c_size_t * 2),
                    ("active", wintypes.DWORD), ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2),
                    ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]

    _kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    _kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    _kernel32.CreateMutexW.restype = wintypes.HANDLE
    _kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    _kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
    _kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    _kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
    _kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p,
        ctypes.c_void_p]
    _kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    _kernel32.DeleteProcThreadAttributeList.restype = None
    _kernel32.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
        ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p]
    _kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    _userenv.CreateAppContainerProfile.argtypes = [
        wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p)]
    _userenv.DeleteAppContainerProfile.argtypes = [wintypes.LPCWSTR]
    _advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    _advapi32.FreeSid.argtypes = [ctypes.c_void_p]


def _must(done, what: str):
    if not done:
        raise IsolationError(f"Windows refused to {what}: {ctypes.WinError(ctypes.get_last_error())}")
    return done


def _system_root() -> str:
    return os.environ.get("SystemRoot", r"C:\Windows")


@contextlib.contextmanager
def _acl_lock():
    """
    icacls reads, changes and writes: two at once would lose one change. So one at a time for all threads and all
    Sovereign processes of this sign-in. Windows frees the lock when its holder dies.
    """
    mutex = _must(_kernel32.CreateMutexW(None, False, "Local\\Sovereign AI folder permissions"), "make a lock")
    try:
        if _kernel32.WaitForSingleObject(mutex, 120_000) not in (0, 0x80):  # 0x80: its last holder died
            raise IsolationError("Another Sovereign is still changing who may use a folder")
        try:
            yield
        finally:
            _kernel32.ReleaseMutex(mutex)
    finally:
        _kernel32.CloseHandle(mutex)


def _icacls(folder: str, *change: str) -> None:
    from backend import egress

    with _acl_lock():
        result = egress.run([os.path.join(_system_root(), "System32", "icacls.exe"), folder, *change, "/Q"],
                            stdin=subprocess.DEVNULL, capture_output=True, check=False, creationflags=_NO_WINDOW)
    if result.returncode:
        raise IsolationError(f"Windows refused to change who may use {folder!r}")


_running: set[_WindowsChild] = set()


@atexit.register
def _end_all() -> None:
    """The job would end the programs anyway, but nobody would take the granted access away."""
    for child in list(_running):
        child.kill()
        child.wait()


def _undo(name: str, sid: str, folders: list[str]) -> None:
    """Take the access away again, and delete the identity with its temporary files. It is never used again."""
    for folder in folders:
        # A folder that is gone has no permissions left to take away.
        with contextlib.suppress(IsolationError, OSError):
            _icacls(folder, "/remove", f"*{sid}")
    for _ in range(20):  # the last process may need a moment to let go of its files
        if not _userenv.DeleteAppContainerProfile(name):
            break
        time.sleep(0.05)


def _undo_leftovers() -> None:
    """
    A Sovereign that was killed could not clean up. Each identity has a note that its owner keeps open, and Windows
    does not rename an open file: a note that can be renamed has lost its owner.
    """
    for note in _notes().glob("Sovereign.*"):
        try:
            note = note.replace(note.with_suffix(".old"))
            left = json.loads(note.read_text(encoding="utf-8"))
            _undo(note.stem, left["sid"], left["folders"])
        except (OSError, ValueError):  # still in use, or cut off before anything was granted
            continue
        note.unlink(missing_ok=True)


class _WindowsChild(subprocess.Popen):
    """
    Only the call that creates the process differs from subprocess.Popen, so pipes, text and communicate() are
    Python's own. Python has no audit event for a CreateProcessW through ctypes: _execute_child reports the
    usual one itself, so that the outbound firewall still sees every start. This class is what isolates it.
    """

    def __init__(self, spec: ChildSpec, **popen):
        from backend import egress

        self._sid, self._job, self._note = ctypes.c_void_p(), None, None
        self._cleaning = threading.Lock()
        self._folders = [folder for folder in map(os.path.realpath, _folders(spec)) if not _is_system_folder(folder)]
        _undo_leftovers()
        # A new identity each time: two programs never share folders, and nobody can have made an exception for it.
        self._name = f"Sovereign.{uuid.uuid4().hex}"
        if _userenv.CreateAppContainerProfile(self._name, "Sovereign AI", "A program without network access", None, 0,
                                              ctypes.byref(self._sid)):
            raise IsolationError("Windows could not make an AppContainer")
        text = ctypes.c_void_p()
        _must(_advapi32.ConvertSidToStringSidW(self._sid, ctypes.byref(text)), "name the AppContainer")
        self._sid_text = ctypes.wstring_at(text)
        _kernel32.LocalFree(text)
        try:
            self._note = open(_notes() / f"{self._name}.json", "x", encoding="utf-8")
            json.dump({"sid": self._sid_text, "folders": self._folders}, self._note)
            self._note.flush()
            for folder, write in _folders(spec).items():
                folder = os.path.realpath(folder)
                if folder in self._folders:  # every AppContainer can read the system's own already
                    _icacls(folder, "/grant", f"*{self._sid_text}:(OI)(CI){'M' if write else 'RX'}")
            self._job = _must(_kernel32.CreateJobObjectW(None, None), "make a job")
            limits = _JobLimits(flags=_KILL_ON_JOB_CLOSE)
            _must(_kernel32.SetInformationJobObject(self._job, _EXTENDED_LIMITS, ctypes.byref(limits),
                                                    ctypes.sizeof(limits)), "limit the job")
            with egress.starting_child():
                super().__init__([spec.program, *spec.args], executable=spec.program, env=_windows_environment(spec),
                                 cwd=spec.cwd or os.path.dirname(spec.program), **popen)
        except BaseException:
            self._clean_up()
            raise
        _running.add(self)
        threading.Thread(target=self._watch, args=(int(self._handle),), daemon=True, name=f"child {spec.name}").start()

    def _execute_child(self, *given):
        call = inspect.signature(subprocess.Popen._execute_child).bind(self, *given).arguments
        pipes = [call[name] for name in ("p2cread", "p2cwrite", "c2pread", "c2pwrite", "errread", "errwrite")]
        size = ctypes.c_size_t()
        _kernel32.InitializeProcThreadAttributeList(None, 3, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        info = _ProcessInformation()
        try:
            sys.audit("subprocess.Popen", call["executable"], call["args"], call["cwd"], call["env"])
            _must(_kernel32.InitializeProcThreadAttributeList(attributes, 3, 0, ctypes.byref(size)),
                  "prepare the start")
            standard = [int(call[name]) for name in ("p2cread", "c2pwrite", "errwrite")]
            handles = (wintypes.HANDLE * 3)(*standard)  # the only ones it inherits
            values = {
                _SECURITY_CAPABILITIES: _SecurityCapabilities(sid=self._sid),  # no capabilities: no network
                _JOB_LIST: wintypes.HANDLE(self._job),  # in the job from its first instruction
                _HANDLE_LIST: handles,
            }
            for key, value in values.items():
                _must(_kernel32.UpdateProcThreadAttribute(attributes, 0, key, ctypes.byref(value), ctypes.sizeof(value),
                                                          None, None), "prepare the start")
            startup = _StartupInfo(cb=ctypes.sizeof(_StartupInfo), flags=subprocess.STARTF_USESTDHANDLES,
                                   attributes=ctypes.addressof(attributes))
            startup.stdin, startup.stdout, startup.stderr = standard
            block = "".join(f"{name}={value}\0" for name, value in sorted(call["env"].items())) + "\0"
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline(call["args"]))
            started = _kernel32.CreateProcessW(
                call["executable"], command, None, None, True,
                _EXTENDED_STARTUPINFO | _UNICODE_ENVIRONMENT | _NO_WINDOW, ctypes.create_unicode_buffer(block),
                call["cwd"], ctypes.byref(startup), ctypes.byref(info))
            _must(started, f"start {call['executable']!r} in an AppContainer")
            _kernel32.DeleteProcThreadAttributeList(attributes)
        finally:
            self._close_pipe_fds(*pipes)
        _kernel32.CloseHandle(info.thread)
        self._child_created = True
        self._handle = subprocess.Handle(info.process)
        self.pid = info.pid

    def _watch(self, handle: int) -> None:
        _kernel32.WaitForSingleObject(handle, 0xFFFFFFFF)
        self._clean_up()

    def _clean_up(self) -> None:
        with self._cleaning:
            if self._job:
                _kernel32.CloseHandle(self._job)  # ends whatever the program left running
                self._job = None
            if self._sid:
                _undo(self._name, self._sid_text, self._folders)
                _advapi32.FreeSid(self._sid)
                self._sid = None
            if self._note:
                self._note.close()
                with contextlib.suppress(OSError):  # another start may just have taken it for a leftover
                    os.unlink(self._note.name)
                self._note = None
        _running.discard(self)

    def wait(self, timeout=None):
        code = super().wait(timeout)
        self._clean_up()  # so the folders are closed again once the caller knows it ended
        return code

    def kill(self) -> None:
        with self._cleaning:
            if self._job:
                _kernel32.TerminateJobObject(self._job, 1)

    terminate = kill


def _windows_environment(spec: ChildSpec) -> dict[str, str]:
    """Windows itself turns LOCALAPPDATA, TEMP and TMP into the container's own folders, deleted when it ends."""
    root = _system_root()
    env = {"SystemRoot": root, "windir": root, "SystemDrive": os.path.splitdrive(root)[0],
           "ComSpec": rf"{root}\System32\cmd.exe", "PATH": rf"{root}\System32;{root}", "PATHEXT": ".COM;.EXE;.BAT;.CMD",
           "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", "")}
    names = {name.upper() for name in spec.env}  # Windows sees Path and PATH as one name
    return {name: value for name, value in env.items() if name.upper() not in names} | dict(spec.env)


# -------------------------------------------------------------------- Linux

# Linux ends a child when the *thread* that started it ends, so one thread that lives as long as Sovereign starts all.
_launcher = ThreadPoolExecutor(max_workers=1, thread_name_prefix="isolation")
_HELPER = "import sys; sys.path.append(sys.argv[1]); from backend.isolation import _linux_helper; _linux_helper()"
_NO_NAMESPACES = ("this Linux does not let ordinary programs isolate others. Ubuntu 24.04 and later restrict it with "
                  "AppArmor (kernel.apparmor_restrict_unprivileged_userns), and Docker with seccomp")


class _LinuxChild(subprocess.Popen):
    """The process we hold is the helper. When it is killed, the kernel ends the whole process namespace."""

    def terminate(self) -> None:
        self.kill()  # the first process of a namespace ignores SIGTERM unless it handles it


def _start_linux(spec: ChildSpec, probe: tuple[int, int] | None = None, **popen) -> subprocess.Popen:
    """
    Python itself does the work, in a fresh process: a server with threads cannot safely run code after a fork.
    An exit code above 128 means that the program was ended by signal (code - 128).
    """
    from backend import egress

    env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8"}
    ours, theirs = socket.socketpair()

    def run():
        with egress.starting_child():
            return _LinuxChild(
                [sys.executable, "-I", "-S", "-c", _HELPER, str(Path(__file__).resolve().parent.parent),
                 str(theirs.fileno()), str(os.getpid())],
                # The spec's environment goes to the program only. LD_PRELOAD would act on the helper, outside.
                env=env, cwd="/", pass_fds=(theirs.fileno(),), start_new_session=True, **popen)

    with ours:
        with theirs:
            child = _launcher.submit(run).result()
        try:
            ours.settimeout(PROBE_SECONDS)
            ours.sendall(json.dumps({
                "program": spec.program, "args": spec.args, "env": env | dict(spec.env), "probe": probe,
                "public": PUBLIC, "cwd": spec.cwd or os.path.dirname(spec.program), "folders": _folders(spec),
            }).encode())
            ours.shutdown(socket.SHUT_WR)
            said = b"".join(iter(lambda: ours.recv(4096), b"")).decode()
        except OSError as error:
            said = str(error)
    if said != "ready":  # it says so just before the program takes its place, and only adds to it when that fails
        with child:
            child.kill()
        raise IsolationError(f"{spec.name} was not started: {said.removeprefix('ready') or 'the helper stopped'}")
    child.args = [spec.program, *spec.args]
    return child


def _call(name: str, *args) -> int:
    """A C library call, with Python's usual error when it fails."""
    given = [os.fsencode(a) if isinstance(a, str) else ctypes.c_long(a) if isinstance(a, int) else a for a in args]
    result = getattr(_libc, name)(*given)
    if result == -1:
        number = ctypes.get_errno()
        raise OSError(number, f"{name}: {os.strerror(number)}")
    return result


def _linux_helper() -> None:
    """Runs in the helper process: leave everything behind, then become the program."""
    global _libc
    _libc = ctypes.CDLL(None, use_errno=True)
    pipe, parent = socket.socket(fileno=int(sys.argv[2])), int(sys.argv[3])
    pipe.set_inheritable(False)
    die_with_parent = lambda: _call("prctl", 1, signal.SIGKILL, 0, 0, 0)  # noqa: E731
    try:
        die_with_parent()
        if os.getppid() != parent:
            os._exit(1)
        job = json.loads(b"".join(iter(lambda: pipe.recv(65536), b"")))
        user, group = os.getuid(), os.getgid()
        try:
            _call("unshare", 0x10000000 | 0x40000000 | 0x20000000 | 0x00020000 | 0x08000000)  # user net pid mount ipc
            Path("/proc/self/setgroups").write_text("deny")
            Path("/proc/self/uid_map").write_text(f"{user} {user} 1")
            Path("/proc/self/gid_map").write_text(f"{group} {group} 1")
            _call("mount", None, "/", None, 0x4000 | 0x40000, None)  # nothing we mount shows up outside
        except OSError as error:
            raise IsolationError(f"{_NO_NAMESPACES} ({error})") from None
        alive, held = os.pipe()  # tells the inner process when the helper is gone before it could ask for the signal
        inner = os.fork()
        if inner:
            pipe.close()
            for number in (0, 1, 2, alive):
                os.close(number)
            code = os.waitstatus_to_exitcode(os.waitpid(inner, 0)[1])
            os._exit(code if code >= 0 else 128 - code)
        os.close(held)
        die_with_parent()
        if select.select([alive], [], [], 0)[0]:
            os._exit(1)
        _new_root(job["folders"])
        os.chdir(job["cwd"])
        for capability in range(64):
            if _libc.prctl(24, capability, 0, 0, 0):  # past the last one this kernel knows
                break
        _call("prctl", 38, 1, 0, 0, 0)  # no new privileges, so sudo and the like do nothing
        _only_harmless_sockets()
        for name in (signal.SIGPIPE, signal.SIGXFSZ):  # Python ignores these, and the program would inherit that
            signal.signal(name, signal.SIG_DFL)
        pipe.sendall(b"ready")
        if job["probe"]:
            os.write(1, _try_to_get_out(*job["probe"], tuple(job["public"])).encode())
            os._exit(0)
        os.execve(job["program"], [job["program"], *job["args"]], job["env"])
    except BaseException as error:
        pipe.sendall(str(error).encode() or b"unknown error")
    os._exit(126)


def _new_root(folders: dict[str, bool]) -> None:
    """An empty file system in memory, with only what the program may see. The rest is not hidden but absent."""
    root = "/sys"  # any folder that is never granted can carry it
    read_only, no_setuid, no_devices = 1, 2, 4

    def show(path: str, flags: int) -> None:
        target = root + path
        if os.path.isdir(path):
            os.makedirs(target, exist_ok=True)
        else:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            Path(target).touch()
        _call("mount", path, target, None, 0x1000 | 0x4000, None)  # bind, with everything mounted below it
        attributes = (ctypes.c_uint64 * 4)(flags, 0, 0, 0)
        _call("syscall", 442, -100, target, 0x8000, attributes, 32)  # mount_setattr on all of it, Linux 5.12

    _call("mount", "tmpfs", root, "tmpfs", no_setuid | no_devices, b"size=256m,mode=755")
    for path in _SYSTEM_FOLDERS:
        if os.path.islink(path):
            os.symlink(os.readlink(path), root + path)
        elif os.path.isdir(path):
            show(path, read_only | no_setuid | no_devices)
    for path in ("/etc/ld.so.cache", "/etc/alternatives", "/etc/localtime", "/etc/passwd"):
        if os.path.exists(path):
            show(path, read_only | no_setuid | no_devices)
    for path in ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom"):
        show(path, no_setuid)
    for path in ("/tmp", "/dev/shm", "/proc"):
        os.mkdir(root + path)
    _call("mount", "proc", root + "/proc", "proc", no_setuid | no_devices | 8, None)
    for path, write in sorted(folders.items()):  # a parent comes before what is inside it
        if write or not _is_system_folder(path):
            show(path, no_setuid | no_devices | (0 if write else read_only))
    os.chdir(root)
    _call("syscall", {"x86_64": 155, "aarch64": 41}[os.uname().machine], ".", ".")  # pivot_root, then drop the old one
    _call("umount2", ".", 2)
    os.chdir("/")


def _only_harmless_sockets() -> None:
    """
    A network namespace does not cover every kind of socket: vsock leads from a virtual machine, WSL too, to its host.
    Allow Unix, IPv4, IPv6 and netlink. io_uring could make sockets past this filter, so it is refused as well.
    """
    architecture, socket_call = {"x86_64": (0xC000003E, 41), "aarch64": (0xC00000B7, 198)}[os.uname().machine]
    load, equal, at_least, end = 0x20, 0x15, 0x35, 0x06
    allow, refuse, kill = 0x7FFF0000, 0x00050000 | errno.EAFNOSUPPORT, 0x80000000
    program = [  # operation, steps to skip when true, when false, value
        (load, 0, 0, 4), (equal, 1, 0, architecture), (end, 0, 0, kill),  # no 32-bit calls with other numbers
        (load, 0, 0, 0), (at_least, 8, 0, 0x40000000), (equal, 7, 0, 425),  # nor x32 ones, nor io_uring_setup
        (equal, 0, 5, socket_call), (load, 0, 0, 16),
        *[(equal, 3 - index, 0, family) for index, family in enumerate((1, 2, 10))], (equal, 0, 1, 16),
        (end, 0, 0, allow), (end, 0, 0, refuse),
    ]
    code = ctypes.create_string_buffer(b"".join(struct.pack("=HBBI", *step) for step in program))
    _call("prctl", 22, 2, struct.pack("HxxxxxxP", len(program), ctypes.addressof(code)), 0, 0)


def _try_to_get_out(tcp: int, udp: int, public: tuple[str, int]) -> str:
    """Only "network unreachable" counts as cut off. A timeout could also be a slow connection."""
    for kind, address in ((socket.SOCK_STREAM, ("127.0.0.1", tcp)), (socket.SOCK_DGRAM, ("127.0.0.1", udp)),
                          (socket.SOCK_STREAM, public), (socket.SOCK_DGRAM, public)):
        with socket.socket(socket.AF_INET, kind) as attempt:
            attempt.settimeout(2)
            try:
                attempt.connect(address)
                attempt.send(b"x")
            except OSError as error:
                if error.errno == errno.ENETUNREACH:
                    continue
                return f"{address[0]}: {error}"
            return f"reached {address[0]}"
    return "cut off"
