"""Daily backups and the health check that the monitoring watches."""

from __future__ import annotations

from dataclasses import replace

import pytest
from anki._backend import RustBackend
from anki.collection import Collection

from anki_mcp.config import Settings

from .conftest import call, serving

ALICE = "alice@example.com"


def backups(server):
    return sorted((server.users.folder(ALICE) / "backups").glob("*.colpkg"))


async def test_backup_is_fresh_and_restorable(settings, phone, tmp_path):
    async with serving(replace(settings, backup_hour=0, backup_keep=2)) as server, server.as_user(ALICE) as c:
        await call(c, "list_decks")
        phone.add("Spanish", "gato", "cat")
        phone.sync()
        folder = server.users.folder(ALICE) / "backups"
        folder.mkdir()
        for day in ("2026-01-01", "2026-01-02"):
            (folder / f"collection-{day}.colpkg").touch()

        await server.users.housekeeping()
        files = backups(server)
        assert len(files) == 2 and files[0].name == "collection-2026-01-02.colpkg"
        written = files[1].stat().st_mtime_ns
        await server.users.housekeeping()
        assert backups(server)[1].stat().st_mtime_ns == written  # once a day

        # The export closes the collection; the tools must still work.
        assert (await call(c, "collection_stats"))["notes"] == 3

        restored = tmp_path / "restored.anki2"
        RustBackend().import_collection_package(
            col_path=str(restored),
            backup_path=str(files[1]),
            media_folder=str(tmp_path / "media"),
            media_db=str(tmp_path / "media.db"),
        )
        col = Collection(str(restored))
        assert col.note_count() == 3  # includes the note the phone added after the server's last use
        col.close()


async def test_no_backup_when_off(settings, phone):
    async with serving(settings) as server, server.as_user(ALICE) as c:
        await call(c, "list_decks")
        await server.users.housekeeping()
        assert backups(server) == []


async def test_health_follows_sync(settings, phone):
    async with serving(replace(settings, backup_hour=0)) as server, server.as_user(ALICE) as c:
        await call(c, "list_decks")
        assert (await server.http.get("/healthz")).status_code == 200

        auth = server.users.store(ALICE)._auth_path
        good = auth.read_text()
        auth.write_text(good.replace(settings.sync_endpoint, "http://127.0.0.1:9/"))
        await server.users.housekeeping()
        down = await server.http.get("/healthz")
        assert (down.status_code, down.json()) == (503, {"ok": False})
        assert backups(server) == []

        auth.write_text(good)
        await server.users.housekeeping()  # retries the sync
        assert (await server.http.get("/healthz")).status_code == 200
        await server.users.housekeeping()
        assert len(backups(server)) == 1


@pytest.mark.parametrize(("value", "hour"), [("", 1), ("0", 0), ("off", None)])
def test_backup_hour_setting(monkeypatch, value, hour):
    monkeypatch.setenv("PUBLIC_URL", "https://anki.test")
    monkeypatch.setenv("ALLOWED_USERS", ALICE)
    monkeypatch.setenv("BACKUP_HOUR", value)
    assert Settings.from_env().backup_hour == hour
