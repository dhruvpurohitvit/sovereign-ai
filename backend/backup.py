"""
One encrypted file with everything that belongs to the people here: the database, the chats' folders, the document
index and the audit log. Models and program files are not in it.

    python -m backend.backup create  D:/sovereign.backup
    python -m backend.backup restore D:/sovereign.backup     (stop Sovereign first)

The file. A header holds the scrypt settings, a random salt and a random nonce prefix. After it come pieces of
1 MiB, each sealed with AES-256-GCM. The nonce of a piece is prefix + its number + whether it is the last one
(the STREAM construction), and the header is authenticated with every piece. So a changed byte, a missing end,
pieces in another order or bytes added at the end all fail, and no more than one piece is in memory at a time.
Without the passphrase nothing can be read, not even file names. A lost passphrase cannot be recovered.

Restoring has two steps. unpack() writes to a new folder beside the database, checks the whole file, and touches
nothing else. activate() then moves that folder's contents into place while the server is stopped, and moves what
was there to a folder before-restore-..., which is never deleted. activate() on that folder undoes the restore.
If the power fails in between, call activate() with the same folder again: it goes on where it stopped.

A backup brings back what was deleted after it was made: chats, accounts and permissions. Sign-ins are not
brought back. The audit log that is in use stays when it continues the one in the backup, so restoring never
shortens it.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import struct
import sys
import unicodedata
from contextlib import closing, contextmanager, nullcontext, suppress
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Iterator

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend import audit, move, store, workspace
from backend.db import MIGRATIONS, db
from backend.retention import TABLES_FILE

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

MAGIC = b"SOVBAK1\n"
HEADER = struct.Struct(">8sBBB16s7s")  # magic, scrypt log2(n), r, p, salt, nonce prefix
ENTRY = struct.Struct(">HQq")  # length of the name, size, time changed in ns; a name of length 0 ends the list
PIECE = 1024 * 1024
TAG = 16
LOG_N, R, P = 17, 8, 1  # 128 MiB of memory for each guess at the passphrase
MAX_LOG_N, MAX_P = 18, 4  # a file may ask for 256 MiB and no more
MIN_PASSPHRASE = 12
AUDIT_MOVING = "audit.moving"  # in the unpacked folder while the audit log is being replaced
UNFINISHED = "restore-unfinished"  # exists while files are being replaced, and after a power cut in between
SERVERS = 64  # places in the lock file, one for each server on the same data


class BackupError(Exception):
    """The message can be shown to the owner. Nothing that was in use has been changed."""


# ------------------------------------------------------------ the encrypted file

def _cipher(passphrase: str, log_n: int, r: int, p: int, salt: bytes) -> AESGCM:
    # NFC: the same letters typed on another keyboard can arrive as other bytes.
    secret = unicodedata.normalize("NFC", passphrase).encode("utf-8", "surrogatepass")
    return AESGCM(hashlib.scrypt(secret, salt=salt, n=1 << log_n, r=r, p=p, maxmem=256 * r * (1 << log_n), dklen=32))


def _nonce(prefix: bytes, number: int, last: bool) -> bytes:
    return prefix + struct.pack(">IB", number, last)


class _Writer:
    def __init__(self, file: BinaryIO, passphrase: str):
        salt, self._prefix = secrets.token_bytes(16), secrets.token_bytes(7)
        self._header = HEADER.pack(MAGIC, LOG_N, R, P, salt, self._prefix)
        self._cipher = _cipher(passphrase, LOG_N, R, P, salt)
        self._file, self._waiting, self._number = file, bytearray(), 0
        file.write(self._header)

    def write(self, data: bytes) -> None:
        self._waiting += data
        while len(self._waiting) > PIECE:  # never the last piece here: more follows
            self._seal(bytes(self._waiting[:PIECE]), last=False)
            del self._waiting[:PIECE]

    def finish(self) -> None:
        self._seal(bytes(self._waiting), last=True)

    def _seal(self, piece: bytes, last: bool) -> None:
        self._file.write(self._cipher.encrypt(_nonce(self._prefix, self._number, last), piece, self._header))
        self._number += 1


class _Reader:
    """Gives out only bytes that were authenticated."""

    def __init__(self, file: BinaryIO, passphrase: str):
        self._header = file.read(HEADER.size)
        if len(self._header) != HEADER.size or not self._header.startswith(MAGIC):
            raise BackupError("This is not a Sovereign backup.")
        _, log_n, r, p, salt, self._prefix = HEADER.unpack(self._header)
        if not (LOG_N <= log_n <= MAX_LOG_N and r == R and P <= p <= MAX_P):
            raise BackupError("This backup is damaged: its key settings are out of range.")
        self._cipher = _cipher(passphrase, log_n, r, p, salt)
        self._file, self._number, self._ready = file, 0, b""
        self._next = file.read(PIECE + TAG)

    def _open(self) -> bool:
        """Decrypt the next piece. False after the last one."""
        if self._next is None:
            return False
        sealed, following = self._next, self._file.read(PIECE + TAG)
        try:
            self._ready += self._cipher.decrypt(_nonce(self._prefix, self._number, not following), sealed, self._header)
        except InvalidTag:
            raise BackupError("The passphrase is wrong, or the backup is damaged." if self._number == 0 else
                              "The backup is damaged or incomplete.") from None
        self._number += 1
        self._next = following or None
        return True

    def read(self, size: int) -> bytes:
        while len(self._ready) < size and self._open():
            pass
        data, self._ready = self._ready[:size], self._ready[size:]
        if len(data) < size:
            raise BackupError("The backup is damaged or incomplete.")
        return data

    def finish(self) -> None:
        if self._ready or self._next is not None:  # the last piece is never empty, so it has been opened by now
            raise BackupError("The backup is damaged: something follows its end.")


# ------------------------------------------------------------------ creating

def _data_folder() -> Path:
    return Path(db.db_path).absolute().parent


def _index_folder() -> Path:
    from backend import rag_engine  # slow to import

    return Path(rag_engine.INDEX_FOLDER).absolute()


def _tree(folder: Path) -> Iterator[Path]:
    """All files below the folder. Links are left out: they could lead anywhere."""
    for root, folders, names in os.walk(folder):
        real = os.path.realpath(root)

        def is_link(name: str) -> bool:  # also Windows junctions, which os.walk would follow
            return os.path.normcase(os.path.realpath(os.path.join(root, name))) != os.path.normcase(
                os.path.join(real, name))

        folders[:] = sorted(name for name in folders if not is_link(name))
        yield from (Path(root, name) for name in sorted(names) if not is_link(name))


def _add(out: _Writer, name: str, file: BinaryIO, size: int, changed_ns: int) -> None:
    encoded = name.encode("utf-8", "surrogatepass")
    out.write(ENTRY.pack(len(encoded), size, changed_ns) + encoded)
    while size:
        data = file.read(min(size, PIECE))
        if not data:
            raise BackupError("A file changed while it was being read. Please try again.")
        out.write(data)
        size -= len(data)


def _add_file(out: _Writer, name: str, path: Path) -> None:
    with path.open("rb") as file:
        info = os.fstat(file.fileno())
        _add(out, name, file, info.st_size, info.st_mtime_ns)


def _add_database(out: _Writer, name: str, path: Path) -> None:
    """A copy made by SQLite itself: complete transactions only, while others go on writing."""
    copy = _data_folder() / f"backup-{secrets.token_hex(8)}.tmp"
    try:
        if name == "database.db" and store.in_postgres(str(path)):
            move.export(copy)
        else:
            with closing(sqlite3.connect(path, timeout=30)) as source, closing(sqlite3.connect(copy)) as target:
                source.backup(target)
        _add_file(out, name, copy)
    finally:
        copy.unlink(missing_ok=True)


def _add_audit_log(out: _Writer) -> None:
    if not audit.path().parent.is_dir():
        return
    with audit._locked():  # the newest entry and audit.head must fit together
        full, active, size = audit._open_log()
        head = audit.path().with_name("audit.head")
        head_bytes = head.read_bytes() if head.exists() else b""
    with active or nullcontext():
        for segment in full:
            _add_file(out, f"audit/{segment.name}", segment)
        if active:
            _add(out, "audit/audit.jsonl", active, size, os.fstat(active.fileno()).st_mtime_ns)
    if head_bytes:
        out.write(ENTRY.pack(len(b"audit/audit.head"), len(head_bytes), 0) + b"audit/audit.head" + head_bytes)


def _add_index(out: _Writer) -> None:
    from backend import rag_engine

    folder = _index_folder()
    engine = rag_engine.rag_engine
    with engine._lock if engine else nullcontext():  # no document is added or removed meanwhile
        for path in _tree(folder):
            name = f"index/{path.relative_to(folder).as_posix()}"
            if path.name == "chroma.sqlite3":
                _add_database(out, name, path)
            elif not path.name.startswith("chroma.sqlite3-"):  # its journals are part of the copy
                _add_file(out, name, path)


def _add_chats(out: _Writer) -> None:
    root = Path(workspace.WORKSPACE_DIR)
    for path in _tree(root):
        name = path.relative_to(root)
        if len(name.parts) > 1 and _is_chat_folder(name.parts[0]) and not path.name.startswith(TABLES_FILE):
            _add_file(out, f"workspace/{name.as_posix()}", path)


def _is_chat_folder(name: str) -> bool:
    return name.startswith("session_") and workspace.valid_session_id(name.removeprefix("session_"))


def _reason(error: Exception) -> str:
    """Without the path, which can hold the name of somebody's document."""
    return getattr(error, "strerror", None) or type(error).__name__


def create(path: str | Path, passphrase: str, *, actor: str = "owner") -> int:
    """Write a backup to a new file while the server may go on running. Returns its size in bytes."""
    path = Path(path).absolute()
    if len(passphrase) < MIN_PASSPHRASE:
        raise BackupError(f"Choose a passphrase of at least {MIN_PASSPHRASE} characters.")
    if path.exists():
        raise BackupError("There is already a file with this name.")
    for folder in (Path(workspace.WORKSPACE_DIR), _index_folder()):
        if path.resolve().is_relative_to(folder.resolve()):
            raise BackupError("Choose a place outside the chat folders and the document index.")
    audit.record("backup.create", actor=actor, outcome="allowed")
    part = path.with_name(path.name + ".part")
    try:
        descriptor = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        try:
            with open(descriptor, "wb") as file:
                out = _Writer(file, passphrase)
                _add_database(out, "database.db", Path(db.db_path))
                _add_chats(out)
                _add_index(out)
                _add_audit_log(out)
                out.write(ENTRY.pack(0, 0, 0))
                out.finish()
                file.flush()
                os.fsync(file.fileno())
            part.rename(path)
        except BaseException:
            part.unlink(missing_ok=True)
            raise
    except (OSError, sqlite3.Error, move.MoveError) as error:
        raise BackupError(f"The backup could not be written: {_reason(error)}") from error
    return path.stat().st_size


# ----------------------------------------------------------------- restoring

def _target(folder: Path, name: str) -> Path:
    """Where a file from the backup goes. BackupError for every name that create() would not have written."""
    parts = name.split("/")
    kind = parts[0]
    known = (
        name == "database.db"
        or kind == "audit" and re.fullmatch(r"audit/audit(\.jsonl|\.\d{6,}\.jsonl|\.head)", name)
        or kind == "index" and len(parts) > 1
        or kind == "workspace" and len(parts) > 2 and _is_chat_folder(parts[1])
    )
    if not known or any(part in ("", ".", "..") or "\0" in part for part in parts):
        raise BackupError("The backup holds a file that does not belong in it.")
    if sys.platform == "win32" and any(
            re.search(r'[\\:*?"<>|\x00-\x1f]|[. ]$', part) or PureWindowsPath(part).is_reserved() for part in parts):
        raise BackupError("The backup holds a file name that Windows cannot store.")
    return folder.joinpath(*parts)


def unpack(path: str | Path, passphrase: str, *, actor: str = "owner") -> Path:
    """
    Check the whole backup and write it to a new folder beside the database. Nothing in use is changed. When
    anything is wrong the new folder is removed again. Returns the folder, for activate().
    """
    audit.record("backup.unpack", actor=actor, outcome="allowed")
    folder = _data_folder() / f"restored-{_stamp()}"
    folder.mkdir(mode=0o700)
    try:
        for name in ("workspace", "index", "audit"):  # also when empty: activate() then empties what is in use
            (folder / name).mkdir()
        with open(path, "rb") as file:
            source = _Reader(file, passphrase)
            while (entry := ENTRY.unpack(source.read(ENTRY.size)))[0]:
                length, size, changed_ns = entry
                target = _target(folder, source.read(length).decode("utf-8", "surrogatepass"))
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as out:  # x: a second file of the same name is an error
                    while size:
                        size -= out.write(source.read(min(size, PIECE)))
                os.utime(target, ns=(changed_ns, changed_ns))  # retention counts from it
            source.finish()
        _check_database(folder)
    except BaseException as error:
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(error, (OSError, UnicodeError, sqlite3.Error, struct.error, OverflowError)):
            raise BackupError(f"The backup could not be unpacked: {_reason(error)}") from error
        raise
    return folder


def _check_database(folder: Path) -> None:
    file = folder / "database.db"
    if not file.is_file():
        raise BackupError("The backup holds no database.")
    with closing(sqlite3.connect(file)) as connection, connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise BackupError("The database in the backup is damaged.")
        if connection.execute("PRAGMA user_version").fetchone()[0] > len(MIGRATIONS):
            raise BackupError("The backup was made by a newer version of Sovereign. Update Sovereign first.")
        connection.execute("DELETE FROM auth_sessions")  # a device that was signed out must stay signed out
        # The workspace may be in another place than on the computer the backup comes from.
        for number, session_id, path in connection.execute(
                "SELECT id, session_id, file_path FROM artifacts").fetchall():
            name = re.split(r"[\\/]", path or "")[-1]
            if name and workspace.valid_session_id(session_id or "") \
                    and (folder / "workspace" / f"session_{session_id}" / name).is_file():
                connection.execute("UPDATE artifacts SET file_path = ? WHERE id = ?",
                                   (os.path.join(workspace.session_folder(session_id), name), number))


def activate(folder: str | Path, *, actor: str = "owner") -> Path:
    """
    Put an unpacked backup into use. Refused while the server runs. Returns the folder with the data that was in
    use before. When a file cannot be moved, everything moved so far is put back.
    """
    folder = Path(folder).absolute()
    if not (folder / "database.db").is_file():
        raise BackupError("There is nothing to restore in this folder.")
    live = {"workspace": Path(workspace.WORKSPACE_DIR), "index": _index_folder(), "audit": audit.path().parent}
    try:
        with audit.file_lock(server_lock(), SERVERS):
            for place in live.values():  # moving is all or nothing only within one disk
                if place.parent.is_dir() and os.stat(place.parent).st_dev != os.stat(folder).st_dev:
                    raise BackupError("The data is spread over several disks. "
                                      "Restore by hand from the unpacked folder.")
            if not (folder / AUDIT_MOVING).exists():  # half a log cannot take an entry
                audit.record("backup.restore", actor=actor, outcome="allowed", target=folder.name)
            unfinished = _data_folder() / UNFINISHED
            halfway = unfinished.exists()
            unfinished.write_text(folder.name)
            try:
                before = _replace(folder, live)
            except BackupError:  # it could not be undone
                raise
            except BaseException:
                if not halfway:
                    unfinished.unlink()
                raise
            unfinished.unlink()
    except TimeoutError:
        raise BackupError("Sovereign is still running. Stop it first, then try again.") from None
    except (OSError, sqlite3.Error, move.MoveError) as error:
        raise BackupError(f"Nothing was replaced, a file could not be moved: {_reason(error)}") from error
    audit.record("backup.restore", actor=actor, outcome="info", target=folder.name,
                 reason=f"In use now. The data from before is in {before.name}")
    return before


def _replace(folder: Path, live: dict[str, Path]) -> Path:
    before = _data_folder() / f"before-restore-{_stamp()}"
    before.mkdir(mode=0o700)
    moved: list[tuple[Path, Path]] = []
    moving = folder / AUDIT_MOVING
    stage = moving.read_text() if moving.exists() else ""

    def put(source: Path, target: Path) -> None:
        if source.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            source.rename(target)
            moved.append((source, target))

    try:
        for name in ("index", "workspace"):
            if (folder / name).exists():  # missing: an earlier attempt that was interrupted has done it
                if live[name].exists():
                    put(live[name], before / name)
                else:
                    (before / name).mkdir()  # so that undoing the restore empties it again
                put(folder / name, live[name])
        if stage or not _live_log_continues(folder / "audit"):
            if stage != "new":
                moving.write_text("old")
                for file in [*audit._segments(), audit.path(), audit.path().with_name("audit.head")]:
                    put(file, before / "audit" / file.name)
                moving.write_text("new")  # from here on, what is in use is already the log from the backup
            for file in sorted((folder / "audit").iterdir()):
                put(file, live["audit"] / file.name)
            moving.unlink()
        # The database comes last and is replaced in one step. Were it missing for a moment, a server that
        # starts then would offer the owner's account to the first visitor.
        database = Path(db.db_path)
        if store.in_postgres(str(database)):
            move.export(before / "database.db")
            move.load(folder / "database.db")
            (folder / "database.db").unlink()
            return before
        if database.exists():
            with suppress(sqlite3.Error), closing(sqlite3.connect(database)) as connection:
                connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            for ending in ("-wal", "-shm"):  # only left when that failed; they must not meet the new file
                put(Path(f"{database}{ending}"), before / f"database.db{ending}")
            shutil.copy2(database, before / "database.db")
        os.replace(folder / "database.db", database)
    except BaseException:
        try:
            for source, target in reversed(moved):
                target.rename(source)
            if stage:
                moving.write_text(stage)
            else:
                moving.unlink(missing_ok=True)
        except OSError:
            raise BackupError(f"Moving stopped halfway and could not be undone. Close all programs that use the data "
                              f"and activate {folder.name} again. The data from before is in {before.name}.") from None
        shutil.rmtree(before, ignore_errors=True)
        raise
    return before


def _live_log_continues(unpacked: Path) -> bool:
    """Whether the audit log in use holds the newest entry of the one in the backup, or the backup has none."""
    try:
        head = json.loads((unpacked / "audit.head").read_bytes())
        entry = next(audit.entries(after=head["seq"] - 1), None)
        return entry is not None and entry["hash"] == head["hash"]
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return True


def restore(path: str | Path, passphrase: str, *, actor: str = "owner") -> Path:
    """unpack() and activate(). Returns the folder with the data that was in use before."""
    return activate(unpack(path, passphrase, actor=actor), actor=actor)


def server_lock() -> Path:
    """Every server holds a part of this file while it runs (backend/routes_store.py), and a restore all of it."""
    return _data_folder() / "server.lock"


@contextmanager
def server_running() -> Iterator[None]:
    """Hold a part of server_lock(). Several servers may run on the same data, but none during a restore."""
    file = os.open(server_lock(), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if not _join(file):
            raise BackupError("A backup is being restored. Start Sovereign again when that is done.")
        unfinished = _data_folder() / UNFINISHED
        if unfinished.exists():
            raise BackupError(f"A restore was interrupted, so old and new data are mixed. Activate {unfinished.read_text()} "
                              "again, then start Sovereign.")
        try:
            yield
        finally:
            if sys.platform == "win32":  # on Linux closing the file is enough
                msvcrt.locking(file, msvcrt.LK_UNLCK, 1)  # still at the place that _join() found
    finally:
        os.close(file)


def _join(file: int) -> bool:
    if sys.platform != "win32":
        try:
            fcntl.flock(file, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return True
        except OSError:
            return False
    for place in range(SERVERS):
        os.lseek(file, place, os.SEEK_SET)
        if audit._try_lock(file):
            return True
    return False


def _stamp() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


# ------------------------------------------------------------- command line

def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m backend.backup", description="Back up or restore Sovereign")
    parser.add_argument("action", choices=("create", "restore", "activate"))
    parser.add_argument("path", help="the backup file, or for activate the unpacked folder")
    arguments = parser.parse_args()
    try:
        if arguments.action == "activate":
            before = activate(arguments.path, actor="command line")
        else:
            passphrase = getpass.getpass("Passphrase: ")
            if arguments.action == "create":
                if getpass.getpass("Again: ") != passphrase:
                    raise BackupError("The two passphrases differ.")
                size = create(arguments.path, passphrase, actor="command line")
                print(f"Written: {arguments.path} ({size:,} bytes). Nobody can open it without the passphrase.")
                return
            before = restore(arguments.path, passphrase, actor="command line")
        print(f"Restored. The data from before is in {before}")
    except (BackupError, audit.AuditUnavailable) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
