"""Speed of a large upload through the service with the real 8 MiB chunks. Run with: pytest -m slow -s"""
import hashlib
import tempfile
import time
from datetime import UTC, datetime

import pytest
from dbsupport import database

from app.accounts import MB
from app.core.settings import Settings
from app.db.datasets import Datasets
from app.db.users import Users
from app.uploads.service import UploadService
from app.uploads.storage import FilesystemStorage

NOW = datetime(2027, 3, 1, 12, 0, tzinfo=UTC)
ENV = {"SESSION_SECRET": "s" * 40, "DATABASE_URL": "postgresql+psycopg://u:p@h/d", "VALKEY_URL": "redis://v:6379/0", "STUDENT_QUOTA_MB": "1000"}


@pytest.mark.slow
def test_a_150_mb_file_is_uploaded_and_put_together_quickly_and_intact():
    settings = Settings.from_env(ENV)
    line = b"12345,Ana Horvat,2021-03-05,1234.50,Pula,yes\n"
    payload = (b"id,name,date,amount,city,flag\n" + line * (150 * MB // len(line)))[: 150 * MB]
    with database("sqlite") as db, tempfile.TemporaryDirectory() as directory:
        service = UploadService(settings, db, FilesystemStorage(directory))
        with db.transaction() as tx:
            user = Users(settings.role_settings()).create(tx, email="a@unipu.hr", now=NOW)
            dataset = Datasets().create(tx, owner_id=user.id, title="Big", visibility="private", now=NOW).id
        actor = user.to_actor()
        started = time.perf_counter()
        session = service.start(actor, dataset, "big.csv", len(payload), NOW)
        for n in range(session.total_chunks):
            service.put_chunk(actor, session.upload_id, n, payload[n * session.chunk_size:(n + 1) * session.chunk_size], None, NOW)
        sent = time.perf_counter()
        result = service.finalize(actor, dataset, [session.upload_id], None, NOW)
        finished = time.perf_counter()
        print(f"{len(payload) // MB} MB: chunks {sent - started:.1f}s, finalise {finished - sent:.1f}s")
        assert result.files[0].sha256 == hashlib.sha256(payload).hexdigest() and result.files[0].size_bytes == len(payload)
        assert finished - started < 60
