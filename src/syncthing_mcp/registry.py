"""Instance registry — load Syncthing instances from environment variables."""

import ipaddress
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

from syncthing_mcp import ConfigError
from syncthing_mcp.client import SyncthingClient

DEFAULT_URL = "http://localhost:8384"

# The config.xml lookup order, the <gui> parse and the GUI address rules below
# are copied from syncthing-converge: see the starbase/syncthing-plane README,
# section "Secrets", and config_path() / connection() in syncthing_converge.py.
# The blade takes no dependency on the plane package, so keep the two in step.
# One known difference: the blade's port check also requires ASCII digits;
# the plane's isdigit() accepts other Unicode digits, which int() parses.
_KEY_FORM = re.compile(r"[A-Za-z0-9._~+/=\-]{16,256}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200d\u2028\u2029\u202a-\u202e\u2066-\u2069\ufeff]")


def format_bytes(n: int) -> str:
    """Human-readable byte size.  Delegates to formatters.format_bytes."""
    from syncthing_mcp.formatters import format_bytes as _fb

    return _fb(n)


def daemon_config_path() -> str | None:
    """Path of the daemon's own config.xml, in the syncthing-plane lookup order.

    1. ``$STCONFDIR/config.xml``, then ``$STHOMEDIR/config.xml``, when the variable is set.
    2. macOS: ``~/Library/Application Support/Syncthing/config.xml``.
    3. Linux: ``$XDG_CONFIG_HOME/syncthing/config.xml`` or ``~/.config/syncthing/config.xml``
       when the file exists, else ``syncthing/config.xml`` under ``$XDG_STATE_HOME``
       or ``~/.local/state``.

    Returns None on any other OS.
    """
    for var in ("STCONFDIR", "STHOMEDIR"):
        if os.environ.get(var):
            return os.path.join(os.environ[var], "config.xml")
    if sys.platform == "darwin":
        return os.path.expanduser("~/Library/Application Support/Syncthing/config.xml")
    if sys.platform.startswith("linux"):
        candidates = []
        if os.environ.get("XDG_CONFIG_HOME"):
            candidates.append(os.path.join(os.environ["XDG_CONFIG_HOME"], "syncthing/config.xml"))
        candidates.append(os.path.expanduser("~/.config/syncthing/config.xml"))
        for path in candidates:
            if os.path.exists(path):
                return path
        state = os.environ.get("XDG_STATE_HOME", "")
        base = state if os.path.isabs(state) else os.path.expanduser("~/.local/state")
        return os.path.join(base, "syncthing/config.xml")
    return None


def _read_gui(path: str) -> tuple[ET.Element, str]:
    """Return the ``<gui>`` element and its API key. No message names the key."""
    try:
        root = ET.parse(path).getroot()
    except OSError as exc:
        raise ConfigError(
            f"cannot read Syncthing config {path}: {exc.strerror or type(exc).__name__}"
        ) from None
    except (ET.ParseError, LookupError, ValueError):
        # LookupError: an unknown encoding declaration.
        raise ConfigError(f"Syncthing config {path} is not valid XML") from None
    gui = root.find("gui")
    key = (gui.findtext("apikey") or "") if gui is not None else ""
    if not key:
        raise ConfigError(f"Syncthing config {path} has no GUI API key")
    if not _KEY_FORM.fullmatch(key):
        raise ConfigError(f"Syncthing config {path}: GUI API key has an unexpected form")
    return gui, key


def _loopback_url(addr: str, where: str, tls: bool) -> str:
    """Return the base URL for a loopback address. Refuse any other address."""
    if _CONTROL.search(addr):
        raise ConfigError(f"{where}: GUI address holds a control character")
    hostport = addr.removeprefix("http://").removeprefix("https://")
    host, sep, port = hostport.rpartition(":")
    host = host.strip("[]")
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if not loopback:
        raise ConfigError(
            f"{where}: daemon address {addr} is not loopback; "
            "refused (give the URL explicitly)"
        )
    if not sep or not (port.isascii() and port.isdigit()) or not 1 <= int(port) <= 65535:
        raise ConfigError(f"{where}: invalid daemon port")
    display = f"[{host}]" if ":" in host else host
    return f"{'https' if tls else 'http'}://{display}:{port}"


def _gui_url(gui: ET.Element, path: str) -> tuple[str, bool]:
    """Return (base URL, tls) from the ``<gui>`` address. Only loopback is accepted."""
    addr = gui.findtext("address") or ""
    tls = gui.get("tls", "").lower() == "true" or addr.startswith("https://")
    return _loopback_url(addr, f"Syncthing config {path}", tls), tls


def _local_url(url: str) -> str:
    """Check SYNCTHING_URL when the key comes from the local config.xml.

    The local daemon's key goes only to a loopback address, as in the plane.
    The message does not echo the value, which may hold credentials.
    """
    addr = url.removesuffix("/")
    try:
        return _loopback_url(addr, "SYNCTHING_URL", addr.startswith("https://"))
    except ConfigError:
        raise ConfigError(
            "SYNCTHING_URL must be a loopback address with a port, such as "
            "http://127.0.0.1:8384, when the key comes from the local config.xml; "
            "set SYNCTHING_API_KEY to reach another daemon"
        ) from None


def _from_config(name: str, path: str, url: str | None, *, local: bool = False) -> SyncthingClient:
    """Build a client whose key comes from a config file.

    An explicit URL wins over the GUI address in the file. For an instance
    entry, the address rules then do not apply. For the local node (``local``),
    the URL must still be loopback.
    """
    gui, key = _read_gui(path)
    if url:
        return SyncthingClient(name, _local_url(url) if local else url, key)
    gui_url, tls = _gui_url(gui, path)
    # As in the plane: a loopback TLS GUI has a self-signed certificate.
    return SyncthingClient(name, gui_url, key, verify=not tls)


def load_instances() -> dict[str, SyncthingClient]:
    """Build instance registry from environment variables.

    Supports three modes, first match wins:
      - Multi-instance via SYNCTHING_INSTANCES (JSON object). Each entry gives
        exactly one of ``api_key`` or ``config`` (a file holding the ``<gui>``
        element of a Syncthing config.xml).
      - Single-instance via SYNCTHING_API_KEY + SYNCTHING_URL.
      - Local node: the GUI address and key from the daemon's own config.xml
        (see daemon_config_path). SYNCTHING_URL, when set, wins over the address;
        it must be loopback, because the key is the local daemon's.

    Raises ConfigError with one line, which never holds a key.
    """
    instances_json = os.environ.get("SYNCTHING_INSTANCES", "").strip()

    if instances_json:
        try:
            cfg = json.loads(instances_json)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Invalid SYNCTHING_INSTANCES JSON: {exc}") from None
        if not isinstance(cfg, dict) or not cfg:
            raise ConfigError("SYNCTHING_INSTANCES must be a non-empty JSON object.")
        instances: dict[str, SyncthingClient] = {}
        for name, entry in cfg.items():
            if not isinstance(entry, dict):
                raise ConfigError(f"Instance '{name}' config must be a JSON object.")
            has_key = "api_key" in entry
            if has_key and not isinstance(entry["api_key"], str):
                raise ConfigError(f"Instance '{name}': 'api_key' must be a string.")
            if has_key and not entry["api_key"]:
                has_key = False  # an empty key counts as not given, as SYNCTHING_API_KEY does
            if has_key == ("config" in entry):
                raise ConfigError(
                    f"Instance '{name}' must give exactly one of 'api_key' or 'config'."
                )
            if "config" in entry:
                path = entry["config"]
                if not isinstance(path, str) or not path:
                    raise ConfigError(f"Instance '{name}': 'config' must be a file path.")
                instances[name] = _from_config(name, os.path.expanduser(path), entry.get("url"))
            else:
                url = entry.get("url", DEFAULT_URL)
                instances[name] = SyncthingClient(name, url, entry["api_key"])
        return instances

    # Backward-compatible single-instance mode
    api_key = os.environ.get("SYNCTHING_API_KEY", "")
    if api_key:
        url = os.environ.get("SYNCTHING_URL", DEFAULT_URL)
        return {"default": SyncthingClient("default", url, api_key)}

    # Local node: no key in the environment (#8)
    path = daemon_config_path()
    if path is None or not os.path.exists(path):
        # No daemon config on this host: keep the old keyless default; the
        # server lifespan warns that the key is missing.
        url = os.environ.get("SYNCTHING_URL", DEFAULT_URL)
        return {"default": SyncthingClient("default", url, "")}
    return {"default": _from_config("default", path, os.environ.get("SYNCTHING_URL"), local=True)}


# Module-level registry, initialised at import time.
_instances: dict[str, SyncthingClient] = load_instances()


def get_instance(instance: str | None = None) -> SyncthingClient:
    """Resolve an instance by name, or auto-select when there is only one."""
    if instance is None:
        if len(_instances) == 1:
            return next(iter(_instances.values()))
        names = list(_instances.keys())
        raise ValueError(
            f"Multiple instances configured ({names}). "
            "Specify 'instance' parameter to choose one."
        )
    if instance not in _instances:
        raise ValueError(
            f"Instance '{instance}' not found. Available: {list(_instances.keys())}"
        )
    return _instances[instance]


def get_all_instances() -> dict[str, SyncthingClient]:
    """Return the full instance registry."""
    return _instances


def handle_error_global(e: Exception) -> str:
    """Fallback error handler when instance cannot be determined."""
    if isinstance(e, ValueError):
        return f"Error: {e}"
    return f"Error: {type(e).__name__}: {e}"


def reload_instances() -> None:
    """Re-read environment and rebuild the instance registry (for testing)."""
    global _instances
    _instances = load_instances()
