"""Set a new password for the PostgreSQL administrator (postgres) on this Windows computer, when it is forgotten.

PostgreSQL is told, for a moment, to let `postgres` in without a password from this computer only. The new password is
set, and its access file goes back to exactly what it was. The databases are not touched.

    python scripts/reset_postgres_password.py
"""
import ctypes
import subprocess
import sys
import time
from getpass import getpass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pg8000.dbapi  # noqa: E402
from backend.move import _verifier  # noqa: E402

DATA = Path("C:/Program Files/PostgreSQL/17/data")
OPEN = b"host postgres postgres 127.0.0.1/32 trust\n"


def sign_in(port: int, password: str):
    return pg8000.dbapi.connect(user="postgres", password=password, host="127.0.0.1", port=port, database="postgres", timeout=10)


def reload(data: Path) -> None:
    tool = data.parent / "bin/pg_ctl.exe"
    subprocess.run([tool if tool.exists() else "pg_ctl", "reload", "-D", str(data)], check=True, capture_output=True)


def is_closed(port: int) -> bool:
    """Whether a wrong password is refused again."""
    try:
        sign_in(port, "surely-not-the-password").close()
        return False
    except pg8000.dbapi.DatabaseError as error:
        return "28P01" in str(error)


def wait(check, seconds: float = 10) -> bool:
    end = time.monotonic() + seconds
    while not (done := check()) and time.monotonic() < end:
        time.sleep(0.2)
    return done


def reset(password: str, data: Path = DATA, port: int = 5432, reload=reload) -> None:
    access, copy = data / "pg_hba.conf", data / "pg_hba.conf.before-reset"
    if copy.exists():  # an earlier try was cut off
        access.write_bytes(copy.read_bytes())
    before = access.read_bytes()
    copy.write_bytes(before)
    try:
        access.write_bytes(OPEN + before)
        reload(data)
        if not wait(lambda: not is_closed(port)):
            raise RuntimeError("PostgreSQL did not read its access file again")
        connection = sign_in(port, "")
        try:
            connection.cursor().execute(f"ALTER ROLE postgres PASSWORD '{_verifier(password)}'")
            connection.commit()
        finally:
            connection.close()
    finally:
        access.write_bytes(before)
        reload(data)
        if not wait(lambda: is_closed(port)):
            raise RuntimeError("PostgreSQL still lets everyone on this computer in. Restart the service postgresql-x64-17 now")
        copy.unlink()
    sign_in(port, password).close()


def main() -> None:
    if not ctypes.windll.shell32.IsUserAnAdmin():
        print("Windows asks for your permission now. A new window opens after you press Yes.")
        if ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, f'"{Path(__file__).resolve()}"', None, 1) <= 32:
            print("Not started. Nothing was changed.")
        return
    try:
        print("New password for PostgreSQL. You see nothing while you type; that is normal.")
        password = getpass("New password (8 or more letters and numbers): ")
        if len(password) < 8 or not password.isascii() or not password.isprintable():
            print("Not saved: use at least 8 plain letters, numbers or signs. Nothing was changed.")
        elif password != getpass("The same again: "):
            print("Not saved: the two differ. Nothing was changed.")
        else:
            reset(password)
            print("\nSaved. Type this password on Sovereign's Set-up page and press Connect.")
    except Exception as error:
        print(f"\nIt did not work: {error}")
    input("\nPress Enter to close this window.")


if __name__ == "__main__":
    main()
