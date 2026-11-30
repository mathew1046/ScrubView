import json
import os
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, make_url
from sqlalchemy.schema import CreateSchema, DropSchema


API_DIR = Path(__file__).resolve().parents[1]
BASE_URL = "https://scrubview.test"


@pytest.fixture
def case_directory():
    return API_DIR / "tests" / "fixtures" / "demo-001"


@pytest.fixture
def manifest(case_directory):
    return json.loads((case_directory / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture
def postgres_url(monkeypatch, case_directory):
    """Migrate a fresh schema; never fall back to an application's configured DB."""
    setting = os.environ.get("SCRUBVIEW_TEST_DATABASE_URL")
    if not setting:
        pytest.skip("Set SCRUBVIEW_TEST_DATABASE_URL to a test PostgreSQL database (CREATE SCHEMA required).")
    url = make_url(setting)
    if url.get_backend_name() != "postgresql":
        pytest.fail("SCRUBVIEW_TEST_DATABASE_URL must point to PostgreSQL.")
    url = url.set(drivername="postgresql+psycopg")
    schema = f"scrubview_test_{uuid4().hex}"
    scoped = url.update_query_dict({
        # No public fallback, including for alembic_version. Bound failed lock tests.
        "options": f"-csearch_path={schema} -clock_timeout=15s -cstatement_timeout=30s",
        "application_name": schema,
    })
    monkeypatch.setenv("SCRUBVIEW_DATABASE_URL", scoped.render_as_string(hide_password=False))
    monkeypatch.setenv("SCRUBVIEW_CASE_DIR", str(case_directory))
    monkeypatch.setenv("SCRUBVIEW_MODEL_ENABLED", "false")

    admin = create_engine(url)
    try:
        with admin.begin() as connection:
            # No IF NOT EXISTS: teardown can only run if *this* test created it.
            connection.execute(CreateSchema(schema))
        try:
            migrator = create_engine(scoped)
            try:
                with migrator.begin() as connection:
                    assert connection.exec_driver_sql("SHOW search_path").scalar_one() == schema
                    config = Config(str(API_DIR / "alembic.ini"))
                    config.attributes["connection"] = connection
                    command.upgrade(config, "head")
            finally:
                migrator.dispose()
            yield scoped
        finally:
            with admin.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
    finally:
        admin.dispose()


@pytest.fixture
def observer(postgres_url):
    """Connection pool separate from all of the HTTP workers, in the same schema."""
    engine = create_engine(postgres_url.update_query_dict({"application_name": "scrubview_test_observer"}))
    try:
        yield engine
    finally:
        engine.dispose()


class Browser(TestClient):
    def begin(self):
        response = self.post("/api/demo-sessions")
        response.raise_for_status()
        assert response.json()["revision"] == 0
        return response.json()["view"]

    def state(self):
        response = self.get("/api/session")
        response.raise_for_status()
        return response.json()

    def report(self):
        response = self.get("/api/session/report")
        response.raise_for_status()
        return response.json()

    def command(self, command_id, revision, transcript, *, rendered_revision=None):
        return self._mutation("commands", command_id, revision, rendered_revision, transcript=transcript)

    def action(self, command_id, revision, action, *, rendered_revision=None):
        return self._mutation("view-actions", command_id, revision, rendered_revision, action=action)

    def _mutation(self, endpoint, command_id, revision, rendered_revision, **body):
        return self.post(f"/api/session/{endpoint}", json={
            "command_id": command_id,
            "expected_revision": revision,
            "rendered_revision": revision if rendered_revision is None else rendered_revision,
            **body,
        })


@pytest.fixture
def worker(postgres_url, case_directory):
    """Each context is an independent app, DB pool and HTTP cookie jar."""
    from app.main import create_app

    @contextmanager
    def open_worker(*, directory=case_directory, cookies=None, parse=None, raise_server_exceptions=True):
        engine = create_engine(postgres_url)
        try:
            app = create_app(directory, engine=engine, parse=parse)
            with Browser(app, base_url=BASE_URL, raise_server_exceptions=raise_server_exceptions) as client:
                if cookies is not None:
                    client.cookies.update(cookies)
                yield client
        finally:
            engine.dispose()

    return open_worker


@pytest.fixture
def client(worker):
    with worker() as browser:
        yield browser
