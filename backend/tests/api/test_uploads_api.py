"""The upload endpoints over HTTP, with real sessions, a fake Google and a real (SQLite) database. SKIPS itself when FastAPI is not
installed (it was not run in the environment where it was written) and runs in CI."""
import hashlib

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from apisupport import CHUNK, HEADERS, Api  # noqa: E402
from dbsupport import database  # noqa: E402

from app.db.datasets import Datasets  # noqa: E402

CSV = b"id,name,score\n" + b"".join(f"{i},person{i},{i * 3}\n".encode() for i in range(1, 11))
OCTET = {"Content-Type": "application/octet-stream", **HEADERS}


def setup(db, claims=None):
    api = Api(db)
    client = api.client(claims)
    me = client.get("/api/v1/auth/me").json()
    from datetime import UTC, datetime
    with db.transaction(write=True) as tx:
        dataset = Datasets().create(tx, owner_id=me["id"], title="Heart", visibility="private", now=datetime.now(UTC)).id
    return api, client, dataset


def start(client, dataset, name="data.csv", size=len(CSV)):
    return client.post(f"/api/v1/datasets/{dataset}/uploads", json={"filename": name, "size": size}, headers=HEADERS)


def send_all(client, session, data):
    pieces = [data[i:i + CHUNK] for i in range(0, len(data), CHUNK)]
    for n, piece in enumerate(pieces):
        assert client.put(f"/api/v1/uploads/{session['upload_id']}/chunks/{n}", content=piece, headers=OCTET).status_code == 200


def test_starting_an_upload_reserves_the_quota_and_describes_the_session():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        response = start(client, dataset)
        assert response.status_code == 201
        session = response.json()
        assert session["size"] == len(CSV) and session["chunk_size"] == CHUNK and session["status"] == "open" and session["received"] == []
        assert session["total_chunks"] == -(-len(CSV) // CHUNK)
        assert client.get("/api/v1/auth/me").json()["used_bytes"] == len(CSV)
        api.close()


def test_a_whole_upload_from_start_to_version():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset).json()
        for n in reversed(range(session["total_chunks"])):                                  # any order
            piece = CSV[n * CHUNK:(n + 1) * CHUNK]
            result = client.put(f"/api/v1/uploads/{session['upload_id']}/chunks/{n}", content=piece,
                                headers={**OCTET, "X-Chunk-SHA256": hashlib.sha256(piece).hexdigest()})
            assert result.status_code == 200 and result.json()["total"] == session["total_chunks"]
        assert result.json()["complete"] is True
        done = client.post(f"/api/v1/datasets/{dataset}/versions", json={"uploads": [session["upload_id"]], "note": "first"}, headers=HEADERS)
        assert done.status_code == 201
        version = done.json()
        assert version["number"] == 1 and version["note"] == "first" and version["profile_status"] == "pending"
        [file] = version["files"]
        assert file["filename"] == "data.csv" and file["kind"] == "csv" and file["size_bytes"] == len(CSV)
        assert file["sha256"] == hashlib.sha256(CSV).hexdigest() and "storage_key" not in file and "datasets/" not in done.text
        assert client.get("/api/v1/auth/me").json()["used_bytes"] == len(CSV)                  # stays counted: it is the version now
        api.close()


def test_an_interrupted_upload_reports_what_arrived():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset).json()
        client.put(f"/api/v1/uploads/{session['upload_id']}/chunks/1", content=CSV[CHUNK:2 * CHUNK], headers=OCTET)
        status = client.get(f"/api/v1/uploads/{session['upload_id']}").json()
        assert status["received"] == [1] and status["status"] == "open"
        api.close()


def test_cancelling_gives_the_quota_back():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset).json()
        assert client.delete(f"/api/v1/uploads/{session['upload_id']}", headers=HEADERS).status_code == 204
        assert client.delete(f"/api/v1/uploads/{session['upload_id']}", headers=HEADERS).status_code == 204
        assert client.get("/api/v1/auth/me").json()["used_bytes"] == 0
        api.close()


def test_nothing_works_without_a_session():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        from fastapi.testclient import TestClient
        anonymous = TestClient(api.app, base_url="http://localhost:8080", follow_redirects=False)
        for response in (anonymous.post(f"/api/v1/datasets/{dataset}/uploads", json={"filename": "a.csv", "size": 5}, headers=HEADERS),
                         anonymous.get("/api/v1/uploads/x"), anonymous.put("/api/v1/uploads/x/chunks/0", content=b"x", headers=OCTET),
                         anonymous.delete("/api/v1/uploads/x", headers=HEADERS),
                         anonymous.post(f"/api/v1/datasets/{dataset}/versions", json={"uploads": ["x"]}, headers=HEADERS)):
            assert response.status_code == 401 and response.json()["error"]["code"] == "unauthenticated"
        api.close()


def test_requests_that_change_data_must_come_from_this_site():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset).json()
        bad = {"Origin": "https://evil.example"}
        for response in (client.post(f"/api/v1/datasets/{dataset}/uploads", json={"filename": "a.csv", "size": 5}),
                         client.post(f"/api/v1/datasets/{dataset}/uploads", json={"filename": "a.csv", "size": 5}, headers=bad),
                         client.put(f"/api/v1/uploads/{session['upload_id']}/chunks/0", content=CSV[:CHUNK]),
                         client.delete(f"/api/v1/uploads/{session['upload_id']}", headers=bad),
                         client.post(f"/api/v1/datasets/{dataset}/versions", json={"uploads": [session["upload_id"]]}, headers=bad)):
            assert response.status_code == 403 and response.json()["error"]["code"] == "csrf_failed"
        assert client.get(f"/api/v1/uploads/{session['upload_id']}").status_code == 200             # reading needs no Origin
        api.close()


@pytest.mark.parametrize("body", [{"filename": "a.csv", "size": "100"}, {"filename": "a.csv", "size": True}, {"filename": "a.csv", "size": 1.5},
                                  {"filename": "a.csv"}, {"size": 5}, {"filename": 5, "size": 5}, {}])
def test_the_start_request_is_validated_strictly(body):
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        response = client.post(f"/api/v1/datasets/{dataset}/uploads", json=body, headers=HEADERS)
        assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"
        assert client.get("/api/v1/auth/me").json()["used_bytes"] == 0
        api.close()


def test_refusals_use_the_srs_error_format():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        too_big = start(client, dataset, size=10 ** 12)
        assert too_big.status_code == 413 and too_big.json()["error"]["code"] in ("file_too_large", "quota_exceeded")
        wrong_type = start(client, dataset, name="program.exe")
        assert wrong_type.status_code == 422 and wrong_type.json()["error"]["code"] == "unsupported_extension"
        assert start(client, "no-such-dataset").status_code == 404
        api.close()


def test_chunks_are_checked_for_size_checksum_and_content():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset).json()
        url = f"/api/v1/uploads/{session['upload_id']}/chunks"
        short = client.put(f"{url}/0", content=b"x" * (CHUNK - 1), headers=OCTET)
        assert short.status_code == 422 and short.json()["error"]["code"] == "invalid_chunk"
        wrong = client.put(f"{url}/0", content=CSV[:CHUNK], headers={**OCTET, "X-Chunk-SHA256": "0" * 64})
        assert wrong.status_code == 422 and wrong.json()["error"]["code"] == "chunk_checksum_mismatch"
        assert client.put(f"{url}/99", content=CSV[:CHUNK], headers=OCTET).status_code == 422
        assert client.put(f"{url}/abc", content=CSV[:CHUNK], headers=OCTET).status_code == 422
        assert client.get(f"/api/v1/uploads/{session['upload_id']}").json()["received"] == []
        api.close()


def test_a_body_bigger_than_a_chunk_is_refused_without_being_stored():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset).json()
        response = client.put(f"/api/v1/uploads/{session['upload_id']}/chunks/0", content=b"x" * (CHUNK + 1), headers=OCTET)
        assert response.status_code == 413 and response.json()["error"]["code"] == "chunk_too_large"
        assert api.storage.keys("uploads") == []
        api.close()


def test_a_program_renamed_to_csv_is_refused_at_the_first_chunk():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset, name="report.csv", size=64).json()
        exe = (b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 64)[:CHUNK]
        response = client.put(f"/api/v1/uploads/{session['upload_id']}/chunks/0", content=exe, headers=OCTET)
        assert response.status_code == 422 and response.json()["error"]["code"] == "unsupported_content"
        assert client.get("/api/v1/auth/me").json()["used_bytes"] == 0                      # the quota came back
        api.close()


def test_finishing_an_incomplete_or_empty_request_is_refused():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset).json()
        client.put(f"/api/v1/uploads/{session['upload_id']}/chunks/0", content=CSV[:CHUNK], headers=OCTET)
        incomplete = client.post(f"/api/v1/datasets/{dataset}/versions", json={"uploads": [session["upload_id"]]}, headers=HEADERS)
        assert incomplete.status_code == 409 and incomplete.json()["error"]["code"] == "upload_incomplete"
        empty = client.post(f"/api/v1/datasets/{dataset}/versions", json={"uploads": []}, headers=HEADERS)
        assert empty.status_code == 422 and empty.json()["error"]["code"] == "invalid_upload"
        api.close()


def test_somebody_elses_upload_does_not_exist():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        session = start(client, dataset).json()
        stranger = api.client({"sub": "g-stranger", "email": "stranger@unipu.hr", "name": "Stranger"})
        assert stranger.get(f"/api/v1/uploads/{session['upload_id']}").status_code == 404
        assert stranger.put(f"/api/v1/uploads/{session['upload_id']}/chunks/0", content=CSV[:CHUNK], headers=OCTET).status_code == 404
        assert stranger.delete(f"/api/v1/uploads/{session['upload_id']}", headers=HEADERS).status_code == 404
        assert stranger.post(f"/api/v1/datasets/{dataset}/uploads", json={"filename": "a.csv", "size": 5}, headers=HEADERS).status_code == 404
        api.close()


def test_the_endpoints_are_documented():
    with database("sqlite") as db:
        api, client, dataset = setup(db)
        paths = client.get("/api/openapi.json").json()["paths"]
        assert "post" in paths["/api/v1/datasets/{dataset_id}/uploads"] and "post" in paths["/api/v1/datasets/{dataset_id}/versions"]
        assert set(paths["/api/v1/uploads/{upload_id}"]) == {"get", "delete"} and "put" in paths["/api/v1/uploads/{upload_id}/chunks/{n}"]
        api.close()
