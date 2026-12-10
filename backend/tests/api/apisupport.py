"""A signed-in test client for the upload endpoints (the same idea as the Harness in test_auth_api.py, with a storage added)."""
import io
import tempfile
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from authsupport import ENV, FakeGoogle
from fastapi.testclient import TestClient

from app.core.settings import Settings
from app.main import create_app
from app.uploads.storage import FilesystemStorage

SITE = "http://localhost:8080"
CHUNK = 16


class Api:
    def __init__(self, db, env=None):
        self.directory = tempfile.TemporaryDirectory()
        self.storage = FilesystemStorage(self.directory.name + "/store")
        self.settings = Settings.from_env(env or ENV)
        self.google = FakeGoogle(self.settings)
        self.app = create_app(self.settings, {}, log_stream=io.StringIO(), google=self.google.oidc, database=db, storage=self.storage)
        self.app.state.uploads.chunk_size = CHUNK                    # tiny chunks keep the tests fast
        self.db = db

    def client(self, claims=None):
        """A new browser, signed in as the person in `claims` (Ana Horvat by default)."""
        client = TestClient(self.app, base_url=SITE, follow_redirects=False)
        login = client.get("/api/v1/auth/google/login")
        state = parse_qs(urlsplit(login.headers["location"]).query)["state"][0]
        self.google.cookie, self.google.now, self.google.claims = client.cookies.get("unipu_oauth"), datetime.now(UTC), claims or {}
        assert client.get("/api/v1/auth/google/callback", params={"code": "c", "state": state}).status_code == 303
        return client

    def close(self):
        self.directory.cleanup()


HEADERS = {"Origin": SITE}
