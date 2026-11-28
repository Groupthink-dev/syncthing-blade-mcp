"""Tests for instance registry loading and resolution."""

import json
import logging
import os
import subprocess
import sys

import pytest
import respx
from httpx import ConnectError

from syncthing_mcp import ConfigError, registry
from syncthing_mcp.client import SyncthingClient
from syncthing_mcp.registry import (
    daemon_config_path,
    format_bytes,
    get_instance,
    handle_error_global,
    load_instances,
    reload_instances,
)


class TestFormatBytes:
    def test_zero(self):
        assert format_bytes(0) == "0.0 B"

    def test_bytes(self):
        assert format_bytes(512) == "512.0 B"

    def test_kilobytes(self):
        assert format_bytes(2048) == "2.0 KB"

    def test_megabytes(self):
        assert format_bytes(5 * 1024 * 1024) == "5.0 MB"

    def test_gigabytes(self):
        assert format_bytes(3 * 1024**3) == "3.0 GB"

    def test_terabytes(self):
        assert format_bytes(2 * 1024**4) == "2.0 TB"


class TestLoadInstances:
    def test_single_instance_defaults(self, monkeypatch):
        monkeypatch.delenv("SYNCTHING_INSTANCES", raising=False)
        monkeypatch.setenv("SYNCTHING_API_KEY", "mykey")
        monkeypatch.delenv("SYNCTHING_URL", raising=False)
        instances = load_instances()
        assert "default" in instances
        assert instances["default"].url == "http://localhost:8384"
        assert instances["default"].api_key == "mykey"

    def test_single_instance_custom_url(self, monkeypatch):
        monkeypatch.delenv("SYNCTHING_INSTANCES", raising=False)
        monkeypatch.setenv("SYNCTHING_API_KEY", "mykey")
        monkeypatch.setenv("SYNCTHING_URL", "http://nas.local:8384")
        instances = load_instances()
        assert instances["default"].url == "http://nas.local:8384"

    def test_multi_instance(self, monkeypatch):
        cfg = {
            "alpha": {"url": "http://a:8384", "api_key": "ka"},
            "beta": {"url": "http://b:8384", "api_key": "kb"},
        }
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps(cfg))
        instances = load_instances()
        assert len(instances) == 2
        assert instances["alpha"].url == "http://a:8384"
        assert instances["beta"].api_key == "kb"

    def test_invalid_json(self, monkeypatch):
        monkeypatch.setenv("SYNCTHING_INSTANCES", "{bad json")
        with pytest.raises(ValueError, match="Invalid SYNCTHING_INSTANCES JSON"):
            load_instances()

    def test_empty_object(self, monkeypatch):
        monkeypatch.setenv("SYNCTHING_INSTANCES", "{}")
        with pytest.raises(ValueError, match="non-empty"):
            load_instances()

    def test_non_dict_entry(self, monkeypatch):
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps({"a": "not a dict"}))
        with pytest.raises(ValueError, match="must be a JSON object"):
            load_instances()

    def test_url_trailing_slash_stripped(self, monkeypatch):
        monkeypatch.delenv("SYNCTHING_INSTANCES", raising=False)
        monkeypatch.setenv("SYNCTHING_API_KEY", "k")
        monkeypatch.setenv("SYNCTHING_URL", "http://localhost:8384/")
        instances = load_instances()
        assert instances["default"].url == "http://localhost:8384"


class TestGetInstance:
    def test_auto_select_single(self, monkeypatch, single_instance_env):
        reload_instances()
        inst = get_instance(None)
        assert inst.name == "default"

    def test_explicit_name(self, monkeypatch, multi_instance_env):
        reload_instances()
        inst = get_instance("alpha")
        assert inst.name == "alpha"

    def test_missing_name(self, monkeypatch, multi_instance_env):
        reload_instances()
        with pytest.raises(ValueError, match="not found"):
            get_instance("nonexistent")

    def test_ambiguous_without_name(self, monkeypatch, multi_instance_env):
        reload_instances()
        with pytest.raises(ValueError, match="Multiple instances"):
            get_instance(None)


class TestHandleErrorGlobal:
    def test_value_error(self):
        msg = handle_error_global(ValueError("bad input"))
        assert msg == "Error: bad input"

    def test_generic_error(self):
        msg = handle_error_global(RuntimeError("boom"))
        assert "RuntimeError" in msg
        assert "boom" in msg


# ---------------------------------------------------------------------------
# #8 — instance config with no plaintext API key
# ---------------------------------------------------------------------------

KEY = "0123456789abcdef0123456789abcdef"  # gitleaks:allow (synthetic test key)
KEY_B = "fedcba9876543210fedcba9876543210"  # gitleaks:allow (synthetic test key)
KEY_C = "00112233445566778899aabbccddeeff"  # gitleaks:allow (synthetic test key)

_LOOKUP_VARS = (
    "SYNCTHING_INSTANCES", "SYNCTHING_API_KEY", "SYNCTHING_URL",
    "STCONFDIR", "STHOMEDIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
)


def write_gui(path, *, address="127.0.0.1:8384", key=KEY, tls="false"):
    """Write a config file that holds only the <gui> element."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "<configuration>\n"
        f'  <gui tls="{tls}">\n'
        f"    <address>{address}</address>\n"
        f"    <apikey>{key}</apikey>\n"
        "  </gui>\n"
        "</configuration>\n"
    )
    return path


@pytest.fixture
def home(monkeypatch, tmp_path):
    """No key in the environment, and a temporary HOME. Restores the registry."""
    for var in _LOOKUP_VARS:
        monkeypatch.delenv(var, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(registry, "_instances", registry._instances)
    return home


def only(instances):
    assert list(instances) == ["default"]
    return instances["default"]


class TestDaemonConfigLookup:
    """Each step of the syncthing-plane README "Secrets" order."""

    def test_stconfdir_first(self, home, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "darwin")
        write_gui(tmp_path / "conf" / "config.xml", key=KEY)
        write_gui(tmp_path / "sthome" / "config.xml", key=KEY_B)
        write_gui(home / "Library/Application Support/Syncthing/config.xml", key=KEY_C)
        monkeypatch.setenv("STCONFDIR", str(tmp_path / "conf"))
        monkeypatch.setenv("STHOMEDIR", str(tmp_path / "sthome"))
        assert only(load_instances()).api_key == KEY

    def test_sthomedir_second(self, home, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "darwin")
        write_gui(tmp_path / "sthome" / "config.xml", key=KEY_B)
        write_gui(home / "Library/Application Support/Syncthing/config.xml", key=KEY_C)
        monkeypatch.setenv("STHOMEDIR", str(tmp_path / "sthome"))
        assert only(load_instances()).api_key == KEY_B

    def test_macos_path(self, home, monkeypatch):
        monkeypatch.setattr(sys, "platform", "darwin")
        write_gui(home / "Library/Application Support/Syncthing/config.xml", key=KEY_C)
        write_gui(home / ".config/syncthing/config.xml", key=KEY_B)
        client = only(load_instances())
        assert (client.url, client.api_key, client.verify) == ("http://127.0.0.1:8384", KEY_C, True)

    def test_linux_xdg_config_home(self, home, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        write_gui(tmp_path / "xdg/syncthing/config.xml", key=KEY)
        write_gui(home / ".config/syncthing/config.xml", key=KEY_B)
        assert only(load_instances()).api_key == KEY

    def test_linux_dot_config(self, home, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-empty"))
        write_gui(home / ".config/syncthing/config.xml", key=KEY_B)
        write_gui(home / ".local/state/syncthing/config.xml", key=KEY_C)
        assert only(load_instances()).api_key == KEY_B

    def test_linux_xdg_state_home(self, home, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
        write_gui(tmp_path / "state/syncthing/config.xml", key=KEY)
        assert only(load_instances()).api_key == KEY

    def test_linux_local_state(self, home, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("XDG_STATE_HOME", "relative/state")  # not absolute: ignored
        write_gui(home / ".local/state/syncthing/config.xml", key=KEY_C)
        assert only(load_instances()).api_key == KEY_C

    def test_other_os_has_no_path(self, home, monkeypatch):
        monkeypatch.setattr(sys, "platform", "win32")
        assert daemon_config_path() is None

    @pytest.mark.parametrize("platform", ["darwin", "linux", "win32"])
    def test_no_config_keeps_keyless_default(self, home, monkeypatch, platform):
        monkeypatch.setattr(sys, "platform", platform)
        client = only(load_instances())
        assert (client.url, client.api_key) == ("http://localhost:8384", "")

    def test_api_key_env_skips_lookup(self, home, monkeypatch, tmp_path):
        write_gui(tmp_path / "conf/config.xml", key=KEY)
        monkeypatch.setenv("STCONFDIR", str(tmp_path / "conf"))
        monkeypatch.setenv("SYNCTHING_API_KEY", "mykey")
        assert only(load_instances()).api_key == "mykey"

    @pytest.mark.parametrize(
        ("value", "url"),
        [
            ("http://127.0.0.1:8385", "http://127.0.0.1:8385"),
            ("http://localhost:8385/", "http://localhost:8385"),
            ("https://[::1]:8385", "https://[::1]:8385"),
        ],
    )
    def test_syncthing_url_wins_over_address(self, home, monkeypatch, tmp_path, value, url):
        # SYNCTHING_URL wins over a refused address in the file. An explicit
        # URL keeps TLS verification on.
        write_gui(tmp_path / "conf/config.xml", address="0.0.0.0:8384")
        monkeypatch.setenv("STCONFDIR", str(tmp_path / "conf"))
        monkeypatch.setenv("SYNCTHING_URL", value)
        client = only(load_instances())
        assert (client.url, client.api_key, client.verify) == (url, KEY, True)

    @pytest.mark.parametrize(
        "value",
        [
            "http://nas.local:8384",
            "http://192.0.2.10:8384",
            "http://user:secret@127.0.0.1:8384",
            "http://127.0.0.1:8384/rest",
            "http://127.0.0.1",
            "http://127.0.0.1:0",
        ],
    )
    def test_syncthing_url_must_be_loopback(self, home, monkeypatch, tmp_path, value):
        # The local daemon's key never leaves loopback (the plane's rule).
        write_gui(tmp_path / "conf/config.xml", key=KEY)
        monkeypatch.setenv("STCONFDIR", str(tmp_path / "conf"))
        monkeypatch.setenv("SYNCTHING_URL", value)
        with pytest.raises(ConfigError, match="SYNCTHING_URL must be a loopback address") as exc:
            load_instances()
        assert KEY not in str(exc.value)
        assert "secret" not in str(exc.value)
        assert "\n" not in str(exc.value)


class TestGuiAddressRules:
    @pytest.fixture
    def conf(self, home, monkeypatch, tmp_path):
        monkeypatch.setenv("STCONFDIR", str(tmp_path / "conf"))
        return tmp_path / "conf" / "config.xml"

    @pytest.mark.parametrize(
        ("address", "tls", "url", "verify"),
        [
            ("127.0.0.1:8384", "false", "http://127.0.0.1:8384", True),
            ("localhost:8385", "false", "http://localhost:8385", True),
            ("[::1]:8384", "false", "http://[::1]:8384", True),
            ("127.0.0.1:8384", "true", "https://127.0.0.1:8384", False),
            ("https://127.0.0.1:8384", "false", "https://127.0.0.1:8384", False),
            ("http://127.0.0.1:8384", "false", "http://127.0.0.1:8384", True),
        ],
    )
    def test_loopback_addresses(self, conf, address, tls, url, verify):
        write_gui(conf, address=address, tls=tls)
        client = only(load_instances())
        assert (client.url, client.api_key, client.verify) == (url, KEY, verify)

    @pytest.mark.parametrize(
        ("address", "reason"),
        [
            ("0.0.0.0:8384", "not loopback"),
            ("192.0.2.10:8384", "not loopback"),
            ("alpha.example:8384", "not loopback"),
            ("127.0.0.1", "not loopback"),
            ("127.0.0.1:0", "invalid daemon port"),
            ("127.0.0.1:65536", "invalid daemon port"),
            ("127.0.0.1:\uff18\uff13\uff18\uff14", "invalid daemon port"),  # full-width digits
            ("127.0.0.1:8384\u202e", "control character"),
        ],
    )
    def test_refused_addresses(self, conf, address, reason):
        write_gui(conf, address=address)
        with pytest.raises(ConfigError, match=reason) as exc:
            load_instances()
        assert KEY not in str(exc.value)

    @pytest.mark.parametrize(
        ("body", "reason"),
        [
            ("<configuration/>", "no GUI API key"),
            ("<configuration><gui><address>127.0.0.1:8384</address></gui></configuration>", "no GUI API key"),
            ("<configuration><gui><apikey>short</apikey></gui></configuration>", "unexpected form"),
            (f"<configuration><gui><apikey>{KEY} x</apikey></gui></configuration>", "unexpected form"),
            (f"<configuration><gui><apikey>{KEY}</apikey>", "not valid XML"),
            (
                f'<?xml version="1.0" encoding="x-unknown"?><configuration><gui><apikey>{KEY}</apikey></gui></configuration>',
                "not valid XML",
            ),
        ],
    )
    def test_refused_keys(self, conf, body, reason):
        conf.parent.mkdir(parents=True)
        conf.write_text(body)
        with pytest.raises(ConfigError, match=reason) as exc:
            load_instances()
        assert KEY not in str(exc.value)

    def test_unreadable_config(self, conf):
        conf.mkdir(parents=True)  # a directory where the file should be
        with pytest.raises(ConfigError, match="cannot read Syncthing config"):
            load_instances()


class TestInstanceConfigEntry:
    def test_config_with_url(self, home, monkeypatch, tmp_path):
        gui = write_gui(tmp_path / "keys/alpha-gui.xml", key=KEY_B)
        cfg = {
            "alpha": {"url": "http://alpha.local:8384", "config": str(gui)},
            "beta": {"url": "http://beta.local:8384", "api_key": "kb"},
        }
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps(cfg))
        instances = load_instances()
        assert (instances["alpha"].url, instances["alpha"].api_key) == ("http://alpha.local:8384", KEY_B)
        assert (instances["beta"].url, instances["beta"].api_key) == ("http://beta.local:8384", "kb")

    def test_config_without_url_uses_gui_address(self, home, monkeypatch):
        write_gui(home / "gui.xml", address="127.0.0.1:8385", tls="true")
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps({"local": {"config": "~/gui.xml"}}))
        client = load_instances()["local"]
        assert (client.url, client.api_key, client.verify) == ("https://127.0.0.1:8385", KEY, False)

    @pytest.mark.parametrize(
        "entry",
        [
            {"url": "http://a:8384", "api_key": KEY, "config": "/nonexistent/gui.xml"},
            {"url": "http://a:8384"},
            {"url": "http://a:8384", "api_key": ""},
        ],
        ids=["both", "neither", "empty-key"],
    )
    def test_exactly_one_of_api_key_or_config(self, home, monkeypatch, entry):
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps({"alpha": entry}))
        with pytest.raises(ConfigError, match="exactly one of 'api_key' or 'config'") as exc:
            load_instances()
        assert KEY not in str(exc.value)
        assert "\n" not in str(exc.value)

    @pytest.mark.parametrize("value", [42, None, ["k"]])
    def test_api_key_must_be_a_string(self, home, monkeypatch, value):
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps({"alpha": {"url": "http://a:8384", "api_key": value}}))
        with pytest.raises(ConfigError, match="'api_key' must be a string"):
            load_instances()

    @pytest.mark.parametrize("value", ["", 42, None])
    def test_config_must_be_a_path(self, home, monkeypatch, value):
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps({"alpha": {"config": value}}))
        with pytest.raises(ConfigError, match="must be a file path"):
            load_instances()

    def test_missing_config_file_refused(self, home, monkeypatch, tmp_path):
        missing = tmp_path / "absent.xml"
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps({"alpha": {"config": str(missing)}}))
        with pytest.raises(ConfigError, match="cannot read Syncthing config"):
            load_instances()


class TestNoKeyLeak:
    """No key may reach a log line, an error, or tool output (#8)."""

    async def test_key_absent_from_logs_errors_and_tool_output(self, home, monkeypatch, tmp_path, caplog, capsys):
        from syncthing_mcp.models import ReadParams
        from syncthing_mcp.server import app_lifespan
        from syncthing_mcp.tools.instances import syncthing_list_instances
        from syncthing_mcp.tools.system import syncthing_system_status

        caplog.set_level(logging.DEBUG)
        conf = tmp_path / "conf" / "config.xml"
        monkeypatch.setenv("STCONFDIR", str(conf.parent))
        seen: list[str] = []

        # Every refusal: the message names the file, never the key.
        for address in ("0.0.0.0:8384", "127.0.0.1:0", "127.0.0.1:8384\x07"):
            write_gui(conf, address=address)
            with pytest.raises(ConfigError) as exc:
                load_instances()
            seen.append(str(exc.value))
        both = {"alpha": {"api_key": KEY, "config": str(conf)}}
        monkeypatch.setenv("SYNCTHING_INSTANCES", json.dumps(both))
        with pytest.raises(ConfigError) as exc:
            load_instances()
        seen.append(str(exc.value))
        monkeypatch.delenv("SYNCTHING_INSTANCES")

        # A working instance: the start-up lines and tool output, success and failure.
        write_gui(conf)
        reload_instances()
        async with app_lifespan(None):
            pass
        base = "http://127.0.0.1:8384"
        with respx.mock(base_url=base, assert_all_called=False) as router:
            router.get("/rest/system/status").respond(json={"myID": "A" * 8, "uptime": 1})
            router.get("/rest/system/version").respond(json={"version": "v1.28.0"})
            # The raw config holds the key; a tool that dumped it would fail this test.
            router.get("/rest/config").respond(
                json={"folders": [], "devices": [], "gui": {"address": "127.0.0.1:8384", "apiKey": KEY}}
            )
            router.get("/rest/system/connections").respond(json={"connections": {}})
            seen.append(await syncthing_list_instances(ReadParams(concise=False)))
            seen.append(await syncthing_system_status(ReadParams(concise=False)))
            sent = router.calls.last.request.headers["X-API-Key"]
        with respx.mock(base_url=base, assert_all_called=False) as router:
            router.get("/rest/system/status").respond(401, text="unauthorized")
            seen.append(await syncthing_list_instances(ReadParams()))
            seen.append(await syncthing_system_status(ReadParams()))
        with respx.mock(base_url=base, assert_all_called=False) as router:
            router.get("/rest/system/status").mock(side_effect=ConnectError("refused"))
            seen.append(await syncthing_list_instances(ReadParams()))
            seen.append(await syncthing_system_status(ReadParams()))

        out, err = capsys.readouterr()
        seen += [caplog.text, out, err, repr(registry.get_all_instances())]

        assert sent == KEY  # the key was loaded and used, so the checks below are not vacuous
        leaks = [text for text in seen if KEY in text]
        assert leaks == []


class TestStartRefusal:
    """A refused config stops the blade at start with one line on stderr."""

    def run_blade(self, tmp_path, **env):
        base = {k: v for k, v in os.environ.items() if k not in _LOOKUP_VARS}
        base.update(HOME=str(tmp_path), STALLARI_STATE_ROOT=str(tmp_path / "stallari"), **env)
        return subprocess.run(
            [sys.executable, "-m", "syncthing_mcp"],
            env=base, cwd=tmp_path, stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=120,
        )

    def test_both_api_key_and_config(self, tmp_path):
        cfg = {"alpha": {"api_key": KEY, "config": str(tmp_path / "gui.xml")}}
        result = self.run_blade(tmp_path, SYNCTHING_INSTANCES=json.dumps(cfg))
        assert result.returncode == 1
        assert result.stderr.splitlines() == [
            "syncthing-blade-mcp: Instance 'alpha' must give exactly one of 'api_key' or 'config'."
        ]
        assert KEY not in result.stdout + result.stderr

    def test_non_loopback_daemon_address(self, tmp_path):
        write_gui(tmp_path / "conf/config.xml", address="0.0.0.0:8384")
        result = self.run_blade(tmp_path, STCONFDIR=str(tmp_path / "conf"))
        assert result.returncode == 1
        lines = result.stderr.splitlines()
        assert len(lines) == 1 and "is not loopback; refused" in lines[0]
        assert KEY not in result.stdout + result.stderr
