"""Cat profile photos are served over HTTP, not inside the websocket message."""

from __future__ import annotations

import asyncio
import sqlite3

import cv2
import numpy as np

from src.api import ApiMiddleware
from src.baseconfig import CONFIG
from src.database import CatsRepo, _cat_display_cache
from src.server_ui.cats import cat_picture_html
from src.shiny_compat import MAX_QUEUED_BYTES


def _header(messages, name: str) -> str | None:
    wanted = name.lower().encode("latin-1")
    for message in messages:
        if message.get("type") != "http.response.start":
            continue
        for key, value in message.get("headers") or []:
            if key.lower() == wanted:
                return value.decode("latin-1")
    return None


def _body(messages) -> bytes:
    return b"".join(
        message.get("body") or b""
        for message in messages
        if message.get("type") == "http.response.body"
    )


def _invoke(app, path: str, *, method: str = "GET", query: bytes = b""):
    messages = []

    async def scenario():
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": query,
            "headers": [],
            "client": ("127.0.0.1", 1234),
            "server": ("test", 80),
        }

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            messages.append(message)

        await app(scope, receive, send)

    asyncio.run(scenario())
    return messages


def _noisy_jpeg(width: int, height: int, quality: int) -> bytes:
    rng = np.random.default_rng(214)
    img = rng.integers(0, 256, size=(height, width, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    assert ok
    return buf.tobytes()


def _store_raw_photo(database: str, blob: bytes) -> None:
    with sqlite3.connect(database) as conn:
        conn.execute(
            "INSERT INTO cats (id, created_at, name, rfid, cat_image) "
            "VALUES (?, ?, ?, ?, ?)",
            (1, "2024-01-01 00:00:00", "Groß", "AABBCCDDEEFF0011", blob),
        )


def test_manage_card_keeps_a_large_photo_out_of_the_message(tmp_kittyhack_db, monkeypatch):
    blob = _noisy_jpeg(1600, 1600, 95)
    assert len(blob) > MAX_QUEUED_BYTES
    _store_raw_photo(tmp_kittyhack_db, blob)
    _cat_display_cache.clear()
    monkeypatch.setitem(CONFIG, "KITTYHACK_DATABASE_PATH", tmp_kittyhack_db)

    df = CatsRepo.db_get_cats_for_manage(tmp_kittyhack_db)
    row = df.iloc[0]
    assert int(row["cat_image_bytes"]) == len(blob)
    assert "cat_image" not in df.columns

    html = cat_picture_html(row["id"], row["cat_image_bytes"])
    assert "data:image" not in html
    assert f'/cat-photo/1.jpg?v={len(blob)}' in html
    assert len(html.encode("utf-8")) < MAX_QUEUED_BYTES

    called = {"n": 0}

    async def inner(scope, receive, send):
        called["n"] += 1
        await send({"type": "http.response.start", "status": 204, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    app = ApiMiddleware(inner)
    messages = _invoke(app, "/cat-photo/1.jpg", query=f"v={len(blob)}".encode("ascii"))
    assert called["n"] == 0
    assert messages[0]["status"] == 200
    assert _header(messages, "content-type") == "image/jpeg"
    assert _header(messages, "cache-control") == "public, max-age=31536000, immutable"
    body = _body(messages)
    assert body.startswith(b"\xff\xd8")
    assert len(body) < MAX_QUEUED_BYTES
    assert len(body) < len(blob)

    again = CatsRepo.cat_display_jpeg(tmp_kittyhack_db, 1)
    assert again is _cat_display_cache[(1, len(blob))]

    missing = _invoke(app, "/cat-photo/99.jpg")
    assert missing[0]["status"] == 404
    assert called["n"] == 0

    unversioned = _invoke(app, "/cat-photo/1.jpg")
    assert unversioned[0]["status"] == 200
    assert _header(unversioned, "cache-control") == "no-cache"

    rejected = _invoke(app, "/cat-photo/1.jpg", method="POST")
    assert rejected[0]["status"] == 405
    assert called["n"] == 0

    other = _invoke(app, "/manage-cats/")
    assert other[0]["status"] == 204
    assert called["n"] == 1


def test_card_without_a_photo_uses_the_placeholder():
    html = cat_picture_html(3, 0)
    assert "data:image" not in html
    assert "/cat-photo/" not in html
    assert "placeholder-image" in html


def test_startup_shrinks_only_oversized_cat_photos(tmp_kittyhack_db):
    big = _noisy_jpeg(1600, 1200, 90)
    small_img = np.zeros((800, 800, 3), dtype=np.uint8)
    small_img[:, :] = (10, 20, 30)
    ok, small_buf = cv2.imencode(".jpg", small_img, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
    assert ok
    small = small_buf.tobytes()
    with sqlite3.connect(tmp_kittyhack_db) as conn:
        conn.execute(
            "INSERT INTO cats (id, created_at, name, rfid, cat_image) VALUES (?, ?, ?, ?, ?)",
            (1, "2024-01-01 00:00:00", "Groß", "AABBCCDDEEFF0011", big),
        )
        conn.execute(
            "INSERT INTO cats (id, created_at, name, rfid, cat_image) VALUES (?, ?, ?, ?, ?)",
            (2, "2024-01-01 00:00:00", "Klein", "AABBCCDDEEFF0012", small),
        )
        conn.execute(
            "INSERT INTO cats (id, created_at, name, rfid, cat_image) VALUES (?, ?, ?, ?, ?)",
            (3, "2024-01-01 00:00:00", "Kaputt", "AABBCCDDEEFF0013", b"not-a-jpeg"),
        )

    assert CatsRepo.shrink_oversized_cat_photos(tmp_kittyhack_db) == 1

    blob, length = CatsRepo._read_cat_image(tmp_kittyhack_db, 1)
    assert blob is not None and length == len(blob) and length < len(big)
    decoded = cv2.imdecode(np.frombuffer(blob, np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape[0] == 800 and decoded.shape[1] == 800

    kept, _ = CatsRepo._read_cat_image(tmp_kittyhack_db, 2)
    assert kept == small
    broken, broken_len = CatsRepo._read_cat_image(tmp_kittyhack_db, 3)
    assert broken == b"not-a-jpeg" and broken_len == len(b"not-a-jpeg")

    assert CatsRepo.shrink_oversized_cat_photos(tmp_kittyhack_db) == 0


def test_new_cat_photo_is_stored_at_display_size(tmp_kittyhack_db, tmp_path):
    source = _noisy_jpeg(1600, 1200, 90)
    path = tmp_path / "phone.jpg"
    path.write_bytes(source)

    result = CatsRepo.db_add_new_cat(tmp_kittyhack_db, "Mia", "RFID001", str(path))
    assert result.success

    blob, length = CatsRepo._read_cat_image(tmp_kittyhack_db, 0)
    assert blob is not None
    assert length == len(blob)
    assert length < len(source)
    decoded = cv2.imdecode(np.frombuffer(blob, np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None
    assert decoded.shape[0] == 800
    assert decoded.shape[1] == 800
