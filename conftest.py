import os
import sys
import tempfile

# Tests run against a throwaway database, never the real one in storage/.
os.environ.setdefault("SOVEREIGN_DB_PATH", os.path.join(tempfile.mkdtemp(prefix="sovereign-test-"), "test.db"))

os.environ.setdefault("SOVEREIGN_WARM_UP", "0")  # no Ollama in tests

if "SOVEREIGN_DATABASE_URL" in os.environ:  # the same tests on PostgreSQL, one schema for each database file
    os.environ["SOVEREIGN_TEST_SCHEMAS"] = "1"

import pytest  # noqa: E402


from backend import store  # noqa: E402
from backend.auth import hash_password  # noqa: E402
from backend.db import DEFAULT_DB_PATH, db  # noqa: E402
from backend.sharing import Sharing  # noqa: E402

TEST_USER = "tester"
TEST_PASSWORD = "test-password-123"

if not db.user_exists(TEST_USER):
    db.create_user(TEST_USER, "Test User", "tester@example.com", hash_password(TEST_PASSWORD))
    # The owner from the start, also when a test file that runs earlier adds an owner of its own.
    Sharing(DEFAULT_DB_PATH).member(TEST_USER)


@pytest.fixture(autouse=True)
def authenticate_api_test_client(request):
    from fastapi.testclient import TestClient

    client = getattr(request.module, "client", None)
    if isinstance(client, TestClient):
        response = client.post("/auth/login", json={"username": TEST_USER, "password": TEST_PASSWORD})
        assert response.status_code == 200


@pytest.fixture(autouse=True)
def own_list_of_unverified_models(monkeypatch, tmp_path_factory):
    from backend import model_config

    monkeypatch.setattr(model_config, "UNVERIFIED", tmp_path_factory.mktemp("models") / "unverified.json")


@pytest.fixture(autouse=True)
def close_document_indexes():
    """Chroma keeps every index open for good, and Windows allows a process only 512 open files."""
    def systems():
        chroma = sys.modules.get("chromadb.api.shared_system_client")
        return chroma.SharedSystemClient._identifier_to_system if chroma else {}

    before = set(systems())
    yield
    rag = sys.modules.get("backend.rag_engine")
    engine = rag.rag_engine if rag else None
    for name in set(systems()) - before:
        if engine is None or engine.client._identifier != name:
            systems().pop(name).stop()


@pytest.fixture(autouse=True)
def close_waiting_connections():
    """Every database file of a test has its own waiting connections to PostgreSQL, which allows 100 in all."""
    yield
    store.use(store.postgres)


@pytest.fixture
def session_id():
    session_id = db.create_session(user_id=TEST_USER)
    db.save_message(
        session_id=session_id,
        role="user",
        content="Fixture session message",
        model_used=None,
    )
    return session_id


def missing_tool(name, reason):
    """Skip an attack that needs `name`, unless SOVEREIGN_ATTACKS says that it must run here."""
    if name in os.environ.get("SOVEREIGN_ATTACKS", "").split(","):
        pytest.fail(reason)
    pytest.skip(reason)


def pytest_runtest_logreport(report):
    """On GitHub, name a failed test on the summary page: the full log needs a sign-in."""
    if report.failed and os.environ.get("GITHUB_ACTIONS"):
        text = ascii(report.longreprtext[-900:])[1:-1].replace("\\n", "\n").replace("%", "%25").replace("\r", "").replace("\n", "%0A")
        print(f"\n::error title={report.nodeid}::{text}")
