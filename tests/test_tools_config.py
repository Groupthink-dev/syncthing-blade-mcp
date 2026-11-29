"""Tests for config mutation tools (pending, accept/reject, ignores)."""

import json

import pytest

from syncthing_mcp.models import (
    AcceptDeviceInput,
    AcceptFolderInput,
    DeviceInput,
    EmptyInput,
    FolderInput,
    RejectFolderInput,
    SetDefaultIgnoresInput,
    SetIgnoresInput,
)
from syncthing_mcp.registry import reload_instances
from tests.conftest import (
    BASE_URL,
    DEVICE_ID_LOCAL,
    DEVICE_ID_REMOTE,
    DEVICE_ID_REMOTE2,
    FOLDER_ID,
    make_system_status,
)


@pytest.fixture(autouse=True)
def _setup(single_instance_env):
    reload_instances()
    yield
    reload_instances()


class TestPendingDevices:
    async def test_empty(self, mock_api):
        from syncthing_mcp.tools.config import syncthing_pending_devices

        result = json.loads(await syncthing_pending_devices(EmptyInput()))
        assert result["pendingDevices"] == {}


class TestPendingFolders:
    async def test_empty(self, mock_api):
        from syncthing_mcp.tools.config import syncthing_pending_folders

        result = json.loads(await syncthing_pending_folders(EmptyInput()))
        assert result["pendingFolders"] == {}


class TestAcceptDevice:
    async def test_accept(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_accept_device

        mock_api.get("/rest/cluster/pending/devices").respond(json={
            DEVICE_ID_REMOTE2: {"name": "new-device", "address": "10.0.0.5"}
        })
        mock_api.get(f"/rest/config/devices/{DEVICE_ID_REMOTE2}").respond(status_code=404)
        mock_api.get("/rest/config/defaults/device").respond(json={
            "addresses": ["dynamic"],
        })
        mock_api.post("/rest/config/devices").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_accept_device(
            AcceptDeviceInput(device_id=DEVICE_ID_REMOTE2, confirm=True)
        ))
        assert result["status"] == "accepted"
        assert result["name"] == "new-device"

    async def test_existing_device_is_not_replaced(self, mock_api, write_enabled_env):
        # A POST of an existing device ID replaces it with the defaults (#15).
        from syncthing_mcp.tools.config import syncthing_accept_device

        mock_api.get("/rest/cluster/pending/devices").respond(json={
            DEVICE_ID_REMOTE2: {"name": "new-device"}
        })
        mock_api.get(f"/rest/config/devices/{DEVICE_ID_REMOTE2}").respond(json={
            "deviceID": DEVICE_ID_REMOTE2, "name": "configured",
        })
        mock_api.get("/rest/config/defaults/device").respond(json={"addresses": ["dynamic"]})
        post = mock_api.post("/rest/config/devices").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_accept_device(
            AcceptDeviceInput(device_id=DEVICE_ID_REMOTE2, confirm=True)
        ))
        assert post.call_count == 0
        assert "already configured" in result["error"]

    async def test_read_error_is_reported(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_accept_device

        mock_api.get("/rest/cluster/pending/devices").respond(json={DEVICE_ID_REMOTE2: {}})
        mock_api.get(f"/rest/config/devices/{DEVICE_ID_REMOTE2}").respond(status_code=500)
        mock_api.get("/rest/config/defaults/device").respond(json={"addresses": ["dynamic"]})
        post = mock_api.post("/rest/config/devices").respond(status_code=200, content=b"")
        result = await syncthing_accept_device(
            AcceptDeviceInput(device_id=DEVICE_ID_REMOTE2, confirm=True)
        )
        assert post.call_count == 0
        assert "500" in result

    async def test_slash_id_is_refused(self, mock_api, write_enabled_env):
        # No path reaches a config entry whose ID holds a '/' (#17), so the
        # existence check cannot run, and the tool must not POST.
        from syncthing_mcp.tools.config import syncthing_accept_device

        mock_api.get("/rest/cluster/pending/devices").respond(json={"a/b": {}})
        mock_api.get(path__regex=r"^/rest/config/devices/.+").respond(status_code=404)
        mock_api.get("/rest/config/defaults/device").respond(json={"addresses": ["dynamic"]})
        post = mock_api.post("/rest/config/devices").respond(status_code=200, content=b"")
        result = await syncthing_accept_device(AcceptDeviceInput(device_id="a/b", confirm=True))
        assert post.call_count == 0
        assert "'/'" in result


    async def test_encoded_id(self, mock_api, write_enabled_env):
        # The existence check carries the device ID as one path segment (#17).
        from syncthing_mcp.tools.config import syncthing_accept_device

        mock_api.get("/rest/cluster/pending/devices").respond(json={"a?b#c": {}})
        get = mock_api.get(path__regex=r"^/rest/config/devices/.+").respond(status_code=404)
        mock_api.get("/rest/config/defaults/device").respond(json={"addresses": ["dynamic"]})
        mock_api.post("/rest/config/devices").respond(status_code=200, content=b"")
        await syncthing_accept_device(AcceptDeviceInput(device_id="a?b#c", confirm=True))
        assert get.call_count == 1
        assert get.calls.last.request.url.raw_path == b"/rest/config/devices/a%3Fb%23c"


class TestRejectDevice:
    async def test_reject(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_reject_device

        mock_api.delete("/rest/cluster/pending/devices").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_reject_device(
            DeviceInput(device_id=DEVICE_ID_REMOTE2)
        ))
        assert result["status"] == "rejected"


class TestAcceptFolder:
    async def test_accept(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_accept_folder

        mock_api.get("/rest/cluster/pending/folders").respond(json={
            "new-folder": {
                "offeredBy": {
                    DEVICE_ID_REMOTE: {"label": "Shared Docs"},
                }
            }
        })
        mock_api.get("/rest/config/folders").respond(json=[{"id": FOLDER_ID}])
        mock_api.get("/rest/config/folders/new-folder").respond(status_code=404)
        mock_api.get("/rest/config/defaults/folder").respond(json={
            "path": "/home/user/Sync",
            "type": "sendreceive",
        })
        mock_api.post("/rest/config/folders").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_accept_folder(
            AcceptFolderInput(folder_id="new-folder", confirm=True)
        ))
        assert result["status"] == "accepted"
        assert result["label"] == "Shared Docs"

    async def test_existing_folder_is_not_replaced(self, mock_api, write_enabled_env):
        # A POST of an existing folder ID replaces its path and devices (#15).
        from syncthing_mcp.tools.config import syncthing_accept_folder

        mock_api.get("/rest/cluster/pending/folders").respond(json={
            "new-folder": {"offeredBy": {DEVICE_ID_REMOTE: {"label": "Shared Docs"}}}
        })
        mock_api.get("/rest/config/folders").respond(json=[{"id": "new-folder", "path": "/data/docs"}])
        mock_api.get("/rest/config/folders/new-folder").respond(json={
            "id": "new-folder", "path": "/data/docs",
        })
        mock_api.get("/rest/config/defaults/folder").respond(json={"path": "/data/new", "type": "sendreceive"})
        post = mock_api.post("/rest/config/folders").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_accept_folder(
            AcceptFolderInput(folder_id="new-folder", confirm=True)
        ))
        assert post.call_count == 0
        assert "already exists" in result["error"]

    async def test_read_error_is_reported(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_accept_folder

        mock_api.get("/rest/cluster/pending/folders").respond(json={
            "new-folder": {"offeredBy": {DEVICE_ID_REMOTE: {}}}
        })
        mock_api.get("/rest/config/folders").respond(status_code=500)
        mock_api.get("/rest/config/folders/new-folder").respond(status_code=500)
        mock_api.get("/rest/config/defaults/folder").respond(json={"path": "/data/new", "type": "sendreceive"})
        post = mock_api.post("/rest/config/folders").respond(status_code=200, content=b"")
        result = await syncthing_accept_folder(
            AcceptFolderInput(folder_id="new-folder", confirm=True)
        )
        assert post.call_count == 0
        assert "500" in result

    async def test_existing_slash_id_folder_is_not_replaced(self, mock_api, write_enabled_env):
        # The daemon answers 404 for any path to an ID that holds a '/', even
        # encoded (#17). The check reads the folder list, so a 404 there
        # cannot pass for "absent".
        from syncthing_mcp.tools.config import syncthing_accept_folder

        mock_api.get("/rest/cluster/pending/folders").respond(json={
            "a/b": {"offeredBy": {DEVICE_ID_REMOTE: {"label": "Shared"}}}
        })
        mock_api.get("/rest/config/folders").respond(json=[{"id": "a/b", "path": "/data/ab"}])
        mock_api.get(path__regex=r"^/rest/config/folders/.+").respond(status_code=404)
        mock_api.get("/rest/config/defaults/folder").respond(json={"path": "/data/new", "type": "sendreceive"})
        post = mock_api.post("/rest/config/folders").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_accept_folder(
            AcceptFolderInput(folder_id="a/b", confirm=True)
        ))
        assert post.call_count == 0
        assert "already exists" in result["error"]

    async def test_folder_list_not_a_list_is_an_error(self, mock_api, write_enabled_env):
        # A folder list body that is not a list must not pass for "absent".
        from syncthing_mcp.tools.config import syncthing_accept_folder

        mock_api.get("/rest/cluster/pending/folders").respond(json={
            "new-folder": {"offeredBy": {DEVICE_ID_REMOTE: {}}}
        })
        mock_api.get("/rest/config/folders").respond(json={})
        mock_api.get("/rest/config/folders/new-folder").respond(status_code=404)
        mock_api.get("/rest/config/defaults/folder").respond(json={"path": "/data/new", "type": "sendreceive"})
        post = mock_api.post("/rest/config/folders").respond(status_code=200, content=b"")
        result = await syncthing_accept_folder(AcceptFolderInput(folder_id="new-folder", confirm=True))
        assert post.call_count == 0
        assert "not return a list" in result

    async def test_empty_folder_list(self, mock_api, write_enabled_env):
        # With no folders the daemon returns [] (measured): the folder is new.
        from syncthing_mcp.tools.config import syncthing_accept_folder

        mock_api.get("/rest/cluster/pending/folders").respond(json={
            "new-folder": {"offeredBy": {DEVICE_ID_REMOTE: {}}}
        })
        mock_api.get("/rest/config/folders").respond(json=[])
        mock_api.get("/rest/config/folders/new-folder").respond(status_code=404)
        mock_api.get("/rest/config/defaults/folder").respond(json={"path": "/data/new", "type": "sendreceive"})
        post = mock_api.post("/rest/config/folders").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_accept_folder(AcceptFolderInput(folder_id="new-folder", confirm=True)))
        assert post.call_count == 1
        assert result["status"] == "accepted"

    async def test_not_pending(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_accept_folder

        result = json.loads(await syncthing_accept_folder(
            AcceptFolderInput(folder_id="nonexistent", confirm=True)
        ))
        assert "error" in result


class TestRejectFolder:
    async def test_reject(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_reject_folder

        mock_api.delete("/rest/cluster/pending/folders").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_reject_folder(
            RejectFolderInput(folder_id="some-folder")
        ))
        assert result["status"] == "rejected"


class TestGetIgnores:
    async def test_get(self, mock_api):
        from syncthing_mcp.tools.config import syncthing_get_ignores

        mock_api.get("/rest/db/ignores").respond(json={
            "ignore": ["*.tmp", ".DS_Store"],
            "expanded": ["*.tmp", ".DS_Store"],
        })
        result = json.loads(await syncthing_get_ignores(FolderInput(folder_id=FOLDER_ID)))
        assert len(result["patterns"]) == 2


class TestSetIgnores:
    async def test_set(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_set_ignores

        mock_api.post("/rest/db/ignores").respond(status_code=200, content=b"")
        result = json.loads(await syncthing_set_ignores(
            SetIgnoresInput(folder_id=FOLDER_ID, patterns=["*.log", "node_modules"], confirm=True)
        ))
        assert result["status"] == "updated"
        assert result["count"] == 2


class TestGetDefaultIgnores:
    async def test_get(self, mock_api):
        from syncthing_mcp.tools.config import syncthing_get_default_ignores

        mock_api.get("/rest/config/defaults/ignores").respond(json={"lines": [".DS_Store"]})
        result = json.loads(await syncthing_get_default_ignores(EmptyInput()))
        assert result["lines"] == [".DS_Store"]


class TestSetDefaultIgnores:
    async def test_set(self, mock_api, write_enabled_env):
        from syncthing_mcp.tools.config import syncthing_set_default_ignores

        mock_api.put("/rest/config/defaults/ignores").respond(
            json={"lines": ["Thumbs.db"]},
            headers={"content-type": "application/json"},
        )
        result = json.loads(await syncthing_set_default_ignores(
            SetDefaultIgnoresInput(lines=["Thumbs.db"])
        ))
        assert result["status"] == "updated"
