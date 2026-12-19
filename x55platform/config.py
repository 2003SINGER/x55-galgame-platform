"""Versioned JSON configuration, three-level inheritance and validation.

Inheritance:
    defaults.json
        -> hosts/<host_id>.json
            -> games/<game_id>.json["hosts"][host_id]["overrides"]

Nested objects merge recursively; arrays replace wholesale.  The result is a
fully resolved, read-only view for one (game_id, host_id) pair.

Validation is intentionally strict:
* unknown schema versions are rejected
* duplicate JSON keys, host IDs, game IDs and duplicate save roots are rejected
* missing hosts and unknown adapter IDs are rejected
* configuration cannot name executables/commands (only stable data fields)
* one action may have only one source, and one source may have only one action
* lifecycle/exit ownership may not create two exit senders for the same path
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

from .adapters import ADAPTER_CLASSES, adapter_class
from .paths import (
    PathAuditEntry,
    PathIdentity,
    PathResolver,
    identities_conflict,
    validate_declared_vs_actual,
)
from .viewport import Viewport


class ConfigError(ValueError):
    pass


SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = {1, 2}
VALID_LIFECYCLES = {"runemu", "existing_service", "x55_run"}
VALID_INPUT_MODES = {"internal_pointer", "system_pointer", "native"}
VALID_EXIT_METHODS = {"sigterm", "native_quit", "system_hotkey"}
VALID_DPAD_MODES = {"native_nav", "pointer"}
VALID_CURSOR_OWNERS = {"host", "game", "system", "none"}
ALLOWED_SOURCES = {
    "a", "b", "x", "y",
    "start", "select", "l1", "r1", "l2", "r2",
    "dpad_up", "dpad_down", "dpad_left", "dpad_right",
}
RESERVED_CHORD_SOURCES = {"select", "l1"}  # may not be normal action senders
HOST_OWNED_KEYS = {
    "host_id", "adapter_id", "lifecycle", "input_mode", "exit_method",
    "service_unit", "schema_version",
}
# Keys that would turn data into an executable/launch command.  Deliberately
# not forbidden: resource_path (data), adapter_id (registered symbol), notes.
FORBIDDEN_EXEC_KEYS = {
    "executable", "exec", "exe", "command", "commands", "argv", "program",
    "binary", "shell", "shell_command", "launch_command", "script",
    "script_path", "launcher", "path_to_exec", "run_command",
}

DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "config"


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ConfigError(f"duplicate JSON key: {key!r}")
        out[key] = value
    return out


def _load_json(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ConfigError(f"cannot read config {path}: {exc}") from exc
    try:
        return json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except ConfigError:
        raise
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid JSON in {path}: {exc}") from exc


def _is_plain_int(value: Any) -> bool:
    return type(value) is int


def _require_dict(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be an object")
    return value


def _require_str(value: Any, where: str, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ConfigError(f"{where} must be a non-empty string")
    return value


def migrate_document(doc: Any, where: str = "document") -> dict[str, Any]:
    """Upgrade an older supported document in memory to current SCHEMA_VERSION.

    v1 -> v2:
      * add ``save_root_actual = null`` to every game.hosts entry, making the
        distinction between declared and engine-confirmed save paths explicit.
      * bump schema_version to 2.
    Host/default files need no structural change.
    """
    _require_dict(doc, where)
    if "schema_version" not in doc:
        raise ConfigError(f"{where}: missing schema_version")
    version = doc["schema_version"]
    if not _is_plain_int(version) or version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ConfigError(
            f"{where}: unsupported schema_version {version!r}; "
            f"supported: {sorted(SUPPORTED_SCHEMA_VERSIONS)}"
        )
    out = copy.deepcopy(dict(doc))
    if version == 2:
        return out
    # version == 1 migration
    out["schema_version"] = 2
    if "game_id" in out and isinstance(out.get("hosts"), dict):
        for entry in out["hosts"].values():
            if isinstance(entry, dict) and "save_root_actual" not in entry:
                entry["save_root_actual"] = None
    return out


def _check_schema(doc: Any, where: str) -> dict[str, Any]:
    _require_dict(doc, where)
    return migrate_document(doc, where)


def deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Merge nested objects; arrays (and scalars) replace wholesale."""
    out = copy.deepcopy(dict(base))
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _walk(obj: Any, where: str) -> Iterator[tuple[str, Any]]:
    if isinstance(obj, dict):
        for key, value in obj.items():
            child = f"{where}.{key}" if where else key
            yield child, value
            yield from _walk(value, child)
    elif isinstance(obj, list):
        for i, value in enumerate(obj):
            yield from _walk(value, f"{where}[{i}]")


def _reject_forbidden_exec_keys(doc: Mapping[str, Any], where: str) -> None:
    for path, _value in _walk(doc, where):
        leaf = path.split(".")[-1].split("[")[0].lower()
        if leaf in FORBIDDEN_EXEC_KEYS:
            raise ConfigError(
                f"{path}: config must not define executables/commands; "
                f"adapter_id must point to a registered adapter"
            )


def _validate_binding_list(doc: Mapping[str, Any], where: str) -> None:
    bindings = doc.get("bindings")
    if not isinstance(bindings, list):
        raise ConfigError(f"{where}: bindings must be a list")
    actions: set[str] = set()
    sources: set[str] = set()
    for i, item in enumerate(bindings):
        at = f"{where}.bindings[{i}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{at}: must be an object")
        for field in ("action", "source", "emit"):
            _require_str(item.get(field), f"{at}.{field}")
        action = item["action"]
        source = item["source"]
        emit = item["emit"]
        if action in ("exit", "system_exit", "quit"):
            raise ConfigError(f"{at}: exit is owned by exit_method/exit policy, not a normal binding")
        if action in actions:
            raise ConfigError(
                f"{at}: duplicate action sender for {action!r}; one action may have only one source"
            )
        if source in sources:
            raise ConfigError(f"{at}: source {source!r} is bound more than once")
        if source not in ALLOWED_SOURCES:
            raise ConfigError(f"{at}: unknown gamepad source {source!r}")
        if source in RESERVED_CHORD_SOURCES:
            raise ConfigError(
                f"{at}: source {source!r} is reserved for chord/emergency handling in v1"
            )
        if emit == "pointer_left":
            pass
        elif emit == "pointer_right":
            pass
        elif emit.startswith("key:"):
            if emit == "key:":
                raise ConfigError(f"{at}: empty key code")
            try:
                int(emit.split(":", 1)[1], 16)
            except ValueError as exc:
                raise ConfigError(f"{at}: invalid key emit {emit!r}") from exc
        elif emit.startswith("native:"):
            if len(emit.split(":", 1)[1]) == 0:
                raise ConfigError(f"{at}: empty native action")
        else:
            raise ConfigError(f"{at}: unsupported emit {emit!r}")
        if doc.get("input_mode") == "native" and emit.startswith("pointer_"):
            raise ConfigError(f"{at}: native host must not emit pointer events")
        actions.add(action)
        sources.add(source)


def _validate_effective(doc: Mapping[str, Any], where: str) -> None:
    _require_dict(doc, where)
    _reject_forbidden_exec_keys(doc, where)
    for key in ("host_id", "game_id", "adapter_id", "lifecycle", "input_mode", "exit_method"):
        _require_str(doc.get(key), f"{where}.{key}")

    host_id = doc["host_id"]
    adapter_id = doc["adapter_id"]
    lifecycle = doc["lifecycle"]
    input_mode = doc["input_mode"]
    exit_method = doc["exit_method"]
    cls = adapter_class(adapter_id)
    if cls is None:
        raise ConfigError(f"{where}: adapter_id {adapter_id!r} is not registered")
    if lifecycle not in VALID_LIFECYCLES:
        raise ConfigError(f"{where}: invalid lifecycle {lifecycle!r}")
    if input_mode not in VALID_INPUT_MODES:
        raise ConfigError(f"{where}: invalid input_mode {input_mode!r}")
    if exit_method not in VALID_EXIT_METHODS:
        raise ConfigError(f"{where}: invalid exit_method {exit_method!r}")
    if lifecycle == "runemu" and exit_method != "system_hotkey":
        raise ConfigError(f"{where}: runemu lifecycle must use exit_method='system_hotkey'")
    if exit_method == "system_hotkey" and lifecycle != "runemu":
        raise ConfigError(f"{where}: system_hotkey exit_method requires runemu lifecycle")
    if lifecycle == "existing_service":
        _require_str(doc.get("service_unit"), f"{where}.service_unit")

    display = _require_dict(doc.get("display"), f"{where}.display")
    size = display.get("stage_size")
    if (
        not isinstance(size, list)
        or len(size) != 2
        or not all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in size)
    ):
        raise ConfigError(f"{where}.display.stage_size must be [positive_int, positive_int]")
    if display.get("fit") != "contain":
        raise ConfigError(f"{where}.display.fit must be 'contain' in v1")

    pointer = _require_dict(doc.get("pointer"), f"{where}.pointer")
    dz = pointer.get("deadzone")
    if not isinstance(dz, (int, float)) or isinstance(dz, bool) or not (0 <= float(dz) < 1):
        raise ConfigError(f"{where}.pointer.deadzone must be in [0,1)")
    exponent = pointer.get("curve_exponent")
    if not isinstance(exponent, (int, float)) or isinstance(exponent, bool) or exponent <= 0:
        raise ConfigError(f"{where}.pointer.curve_exponent must be >0")
    max_speed = pointer.get("max_speed_px_s")
    if not isinstance(max_speed, (int, float)) or isinstance(max_speed, bool) or max_speed <= 0:
        raise ConfigError(f"{where}.pointer.max_speed_px_s must be >0")
    ratio = pointer.get("dpad_speed_ratio")
    if not isinstance(ratio, (int, float)) or isinstance(ratio, bool) or not (0 <= ratio <= 1):
        raise ConfigError(f"{where}.pointer.dpad_speed_ratio must be in [0,1]")

    cursor = _require_dict(doc.get("cursor"), f"{where}.cursor")
    owner = cursor.get("owner")
    if owner not in VALID_CURSOR_OWNERS:
        raise ConfigError(f"{where}.cursor.owner invalid: {owner!r}")
    hide = cursor.get("hide_after_ms")
    if not isinstance(hide, (int, float)) or isinstance(hide, bool) or hide < 0:
        raise ConfigError(f"{where}.cursor.hide_after_ms must be >=0")
    _require_str(cursor.get("shape"), f"{where}.cursor.shape")

    if input_mode == "native":
        if owner != "none":
            raise ConfigError(f"{where}: native input_mode requires cursor.owner='none'")
    elif input_mode == "internal_pointer":
        if owner not in ("host", "game"):
            raise ConfigError(f"{where}: internal_pointer requires cursor owner host or game")
    elif input_mode == "system_pointer":
        if owner not in ("system", "game"):
            raise ConfigError(f"{where}: system_pointer requires cursor owner system or game")
    if owner == "host" and not getattr(cls, "supports_host_cursor", False):
        raise ConfigError(f"{where}: adapter {adapter_id!r} cannot own a host-drawn cursor")

    dpad_mode = _require_dict(doc.get("input"), f"{where}.input").get("dpad_mode")
    if dpad_mode not in VALID_DPAD_MODES:
        raise ConfigError(f"{where}.input.dpad_mode invalid: {dpad_mode!r}")
    if dpad_mode == "pointer" and input_mode == "native":
        raise ConfigError(f"{where}: native input_mode cannot use pointer dpad_mode")

    _validate_binding_list(doc, where)

    exit_doc = _require_dict(doc.get("exit"), f"{where}.exit")
    normal_chord = exit_doc.get("normal_chord", True)
    if not isinstance(normal_chord, bool):
        raise ConfigError(f"{where}.exit.normal_chord must be boolean")
    if exit_method == "system_hotkey" and normal_chord:
        raise ConfigError(
            f"{where}: system_hotkey owner plus adapter normal_chord would be duplicate exit senders"
        )
    if exit_method != "system_hotkey" and not normal_chord:
        raise ConfigError(
            f"{where}: adapter-owned exit must keep normal SELECT+START chord enabled"
        )
    chord = exit_doc.get("chord")
    if not isinstance(chord, list) or len(chord) != 2 or not all(isinstance(x, str) for x in chord):
        raise ConfigError(f"{where}.exit.chord must be a 2-string array")
    emer = exit_doc.get("emergency_chord")
    if not isinstance(emer, list) or len(emer) != 3 or not all(isinstance(x, str) for x in emer):
        raise ConfigError(f"{where}.exit.emergency_chord must be a 3-string array")
    hold = exit_doc.get("hold_ms")
    if not isinstance(hold, (int, float)) or isinstance(hold, bool) or hold <= 0:
        raise ConfigError(f"{where}.exit.hold_ms must be >0")

    for name in ("focus", "disconnect", "suspend"):
        _require_dict(doc["input"].get(name), f"{where}.input.{name}")
    if exit_method == "system_hotkey" and doc["input"].get("dpad_mode") != "native_nav":
        # Just a style guard: system-managed hosts in v1 are native/keyboard.
        pass


@dataclass(frozen=True)
class ResolvedConfig:
    store: "ConfigStore"
    defaults: Mapping[str, Any]
    host: Mapping[str, Any]
    game: Mapping[str, Any]
    game_host: Mapping[str, Any]
    document: Mapping[str, Any]

    @property
    def game_id(self) -> str:
        return self.document["game_id"]

    @property
    def host_id(self) -> str:
        return self.document["host_id"]

    @property
    def adapter_id(self) -> str:
        return self.document["adapter_id"]

    @property
    def lifecycle(self) -> str:
        return self.document["lifecycle"]

    @property
    def input_mode(self) -> str:
        return self.document["input_mode"]

    @property
    def exit_method(self) -> str:
        return self.document["exit_method"]

    @property
    def service_unit(self) -> str | None:
        return self.document.get("service_unit")

    @property
    def resource_path(self) -> str:
        return self.document["resource_path"]

    @property
    def save_root(self) -> str | None:
        """Declared save root (backward-compatible name; not proof of writes)."""
        return self.document.get("save_root")

    @property
    def save_root_declared(self) -> str | None:
        return self.document.get("save_root")

    @property
    def save_root_actual(self) -> str | None:
        """Engine-confirmed actual save path; None means unverified/unknown."""
        return self.document.get("save_root_actual")

    @property
    def save_root_verified(self) -> bool:
        return self.save_root_actual is not None

    @property
    def bindings(self) -> list[dict[str, str]]:
        return list(self.document["bindings"])

    @property
    def cursor_owner(self) -> str:
        return self.document["cursor"]["owner"]

    @property
    def cursor_hide_ms(self) -> float:
        return float(self.document["cursor"]["hide_after_ms"])

    @property
    def pointer(self) -> Mapping[str, Any]:
        return self.document["pointer"]

    @property
    def stage_size(self) -> tuple[int, int]:
        s = self.document["display"]["stage_size"]
        return (int(s[0]), int(s[1]))

    def viewport(self) -> Viewport:
        out = self.document["platform"]["output"]
        sw, sh = self.stage_size
        return Viewport.fit_stage(sw, sh, out["width"], out["height"], self.document["display"]["fit"])

    def make_adapter(self) -> Any:
        cls = adapter_class(self.adapter_id)
        if cls is None:
            raise ConfigError(f"adapter_id {self.adapter_id!r} is not registered")
        return cls(self)

    def require_save_root(self) -> str:
        """Return the declared save root or refuse; this is NOT write clearance."""
        if self.save_root is None:
            raise ConfigError(
                f"save_root is unknown for {self.game_id}/{self.host_id}; "
                "refusing any save-writing test"
            )
        return self.save_root

    def require_verified_save_root(self) -> str:
        """Write clearance requires the engine-confirmed actual path.

        A declared ``save_root`` is only a logical locus.  Until the engine's
        real write location was observed (and must agree with the declared
        path after normalization), save-writing tests are refused.
        """
        if self.save_root_actual is None:
            raise ConfigError(
                f"save_root_actual is not verified for {self.game_id}/{self.host_id}; "
                "declared save_root alone is not write clearance"
            )
        return self.save_root_actual

    def with_stage(self, stage_w: int, stage_h: int) -> "ResolvedConfig":
        """Return an in-memory copy with another stage size (for replay tests).

        This is a test/view helper only; it still runs the full effective-config
        validator on the resulting document and never writes config files.
        """
        doc = copy.deepcopy(dict(self.document))
        doc["display"]["stage_size"] = [int(stage_w), int(stage_h)]
        _validate_effective(doc, f"in-memory-stage({self.game_id}/{self.host_id})")
        return ResolvedConfig(
            store=self.store,
            defaults=self.defaults,
            host=self.host,
            game=self.game,
            game_host=self.game_host,
            document=doc,
        )


class ConfigStore:
    def __init__(
        self,
        root: str | Path | None = None,
        *,
        path_resolver: PathResolver | None = None,
    ) -> None:
        self.root = Path(root) if root is not None else DEFAULT_ROOT
        self.path_resolver = path_resolver or PathResolver()
        self.defaults: dict[str, Any] = {}
        self.hosts: dict[str, dict[str, Any]] = {}
        self.games: dict[str, dict[str, Any]] = {}
        self._resolved_cache: dict[tuple[str, str], ResolvedConfig] = {}
        self._save_roots: dict[str, tuple[str, str]] = {}
        self._path_audit: list[PathAuditEntry] = []
        self.migrations: list[str] = []
        self._load()

    # -- loading -------------------------------------------------------
    def _load(self) -> None:
        defaults_path = self.root / "defaults.json"
        raw_defaults = _load_json(defaults_path)
        if isinstance(raw_defaults, dict) and raw_defaults.get("schema_version") == 1:
            self.migrations.append("defaults.json: schema 1 -> 2")
        defaults = _check_schema(raw_defaults, "defaults")
        self.defaults = defaults
        _validate_defaults_shape(defaults)

        host_dir = self.root / "hosts"
        if not host_dir.is_dir():
            raise ConfigError(f"missing config/hosts directory: {host_dir}")
        for path in sorted(host_dir.glob("*.json")):
            raw = _load_json(path)
            if isinstance(raw, dict) and raw.get("schema_version") == 1:
                self.migrations.append(f"{path.name}: schema 1 -> 2")
            _check_schema(raw, path.name)
            raw = migrate_document(raw, path.name)
            host_id = _require_str(raw.get("host_id"), f"{path.name}.host_id")
            if host_id in self.hosts:
                raise ConfigError(f"duplicate host_id: {host_id!r}")
            if path.stem != host_id:
                raise ConfigError(f"{path.name}: host_id {host_id!r} does not match filename")
            self.hosts[host_id] = raw

        # Every host file must be valid on its own (defaults + host), even if a
        # game never references it.  A host must not rely on a game override
        # to fill required host fields.
        for host_id, host in self.hosts.items():
            host_only = deep_merge(self.defaults, host)
            host_only = copy.deepcopy(host_only)
            host_only["game_id"] = "__host_validation__"
            host_only["resource_path"] = ""
            host_only["save_root"] = None
            _validate_effective(host_only, f"host-only({host_id})")

        game_dir = self.root / "games"
        if not game_dir.is_dir():
            raise ConfigError(f"missing config/games directory: {game_dir}")
        for path in sorted(game_dir.glob("*.json")):
            raw = _load_json(path)
            if isinstance(raw, dict) and raw.get("schema_version") == 1:
                self.migrations.append(f"{path.name}: schema 1 -> 2")
            _check_schema(raw, path.name)
            raw = migrate_document(raw, path.name)
            game_id = _require_str(raw.get("game_id"), f"{path.name}.game_id")
            if game_id in self.games:
                raise ConfigError(f"duplicate game_id: {game_id!r}")
            if path.stem != game_id:
                raise ConfigError(f"{path.name}: game_id {game_id!r} does not match filename")
            self.games[game_id] = raw

        if not self.hosts:
            raise ConfigError("no hosts configured")
        if not self.games:
            raise ConfigError("no games configured")

        # Validate all games -> all hosts.  This catches missing hosts, bad
        # overrides, unregistered adapters, bad inheritance etc.
        for game_id in sorted(self.games):
            g = self.games[game_id]
            _validate_game_raw(g, game_id)
            for host_id in g["hosts"]:
                if host_id not in self.hosts:
                    raise ConfigError(
                        f"game {game_id}: host {host_id!r} is missing from config/hosts"
                    )
                self.resolve(game_id, host_id)
            if g["default_host"] not in g["hosts"]:
                raise ConfigError(
                    f"game {game_id}: default_host {g['default_host']!r} has no hosts entry"
                )
        self._validate_save_paths()

    # -- lookups -------------------------------------------------------
    def host_ids(self) -> list[str]:
        return sorted(self.hosts)

    def game_ids(self) -> list[str]:
        return sorted(self.games)

    def iter_resolved(self) -> Iterator[ResolvedConfig]:
        for gid in self.game_ids():
            for hid in sorted(self.games[gid]["hosts"]):
                yield self.resolve(gid, hid)

    def resolve(self, game_id: str, host_id: str | None = None) -> ResolvedConfig:
        if game_id not in self.games:
            raise ConfigError(f"unknown game_id: {game_id!r}")
        g = self.games[game_id]
        if host_id is None:
            host_id = g["default_host"]
        if host_id not in g["hosts"]:
            raise ConfigError(
                f"game {game_id}: host {host_id!r} has no resource/save entry"
            )
        key = (game_id, host_id)
        if key in self._resolved_cache:
            return self._resolved_cache[key]
        gh = _require_dict(g["hosts"][host_id], f"games/{game_id}.hosts.{host_id}")
        for k in ("resource_path", "save_root"):
            if k not in gh:
                raise ConfigError(f"games/{game_id}.hosts.{host_id}: missing {k}")
        if not isinstance(gh["resource_path"], str) or not gh["resource_path"].strip():
            raise ConfigError(
                f"games/{game_id}.hosts.{host_id}.resource_path must be a non-empty string"
            )
        if gh["save_root"] is not None and (
            not isinstance(gh["save_root"], str) or not gh["save_root"].strip()
        ):
            raise ConfigError(
                f"games/{game_id}.hosts.{host_id}.save_root must be null or non-empty string"
            )
        actual_raw = gh.get("save_root_actual")
        if actual_raw is not None and (
            not isinstance(actual_raw, str) or not actual_raw.strip()
        ):
            raise ConfigError(
                f"games/{game_id}.hosts.{host_id}.save_root_actual must be null or non-empty string"
            )
        overrides = gh.get("overrides", {})
        _require_dict(overrides, f"games/{game_id}.hosts.{host_id}.overrides")
        bad_override = sorted(set(overrides) & HOST_OWNED_KEYS)
        if bad_override:
            raise ConfigError(
                f"games/{game_id}.hosts.{host_id}.overrides may not change host-owned keys: {bad_override}"
            )
        _reject_forbidden_exec_keys(overrides, f"games/{game_id}.overrides[{host_id}]")
        host = self.hosts.get(host_id)
        if host is None:
            raise ConfigError(f"missing host: {host_id!r}")
        merged = deep_merge(self.defaults, host)
        merged = deep_merge(merged, overrides)
        merged = copy.deepcopy(merged)
        merged["game_id"] = game_id
        merged["host_id"] = host_id
        merged["resource_path"] = gh["resource_path"]
        merged["save_root"] = gh["save_root"]
        merged["save_root_actual"] = actual_raw
        where = f"resolved({game_id}/{host_id})"
        _validate_effective(merged, where)

        resolved = ResolvedConfig(
            store=self,
            defaults=self.defaults,
            host=host,
            game=g,
            game_host=gh,
            document=merged,
        )
        self._resolved_cache[key] = resolved
        return resolved

    def _validate_save_paths(self) -> None:
        """Normalize declared/actual save paths and reject duplicate/overlap.

        Runs once after all hosts and games have been resolved.  Comparisons use
        the resolver's canonical identity so trailing slash, ``.``, ``..``,
        case-only differences, symlinks (via virtual map / realpath) and prefix
        overlap are all handled before any write test can proceed.
        """
        pairs: list[tuple[str, str, ResolvedConfig]] = []
        for gid in sorted(self.games):
            for hid in sorted(self.games[gid]["hosts"]):
                pairs.append((gid, hid, self.resolve(gid, hid)))

        audit: list[PathAuditEntry] = []
        for gid, hid, r in pairs:
            declared = r.save_root_declared
            actual = r.save_root_actual
            di = self.path_resolver.identity(declared) if declared is not None else None
            ai = self.path_resolver.identity(actual) if actual is not None else None
            if di is not None and ai is not None:
                consistent, why = validate_declared_vs_actual(di, ai)
                if not consistent:
                    raise ConfigError(
                        f"save path declared vs actual inconsistent ({why}) for {gid}/{hid}: "
                        f"declared={declared!r} -> {di.canonical!r}; "
                        f"actual={actual!r} -> {ai.canonical!r}"
                    )
                # If actual mapped through a symlink to declared's canonical,
                # actual's canonical is the same identity.  Keep both for audit.
                status = "verified"
            elif ai is not None:
                status = "verified_actual_only"
            elif di is not None:
                status = "declared_only_unverified"
            else:
                status = "unknown"
            audit.append(
                PathAuditEntry(
                    game_id=gid,
                    host_id=hid,
                    declared=declared,
                    actual=actual,
                    declared_identity=di,
                    actual_identity=ai,
                    verified=ai is not None,
                    status=status,
                )
            )

        # Cross-entry conflict detection.  Compare every canonical identity
        # carried by an entry (declared and actual, even when equal) against
        # every other entry.  Same-entry declared-vs-actual consistency was
        # already checked above.
        def roots_of(entry: PathAuditEntry) -> list[tuple[str, PathIdentity]]:
            out: list[tuple[str, PathIdentity]] = []
            if entry.declared_identity is not None:
                out.append(("declared", entry.declared_identity))
            if entry.actual_identity is not None:
                out.append(("actual", entry.actual_identity))
            return out

        for i, a in enumerate(audit):
            for b in audit[i + 1 :]:
                for a_kind, ai in roots_of(a):
                    for b_kind, bi in roots_of(b):
                        conflict, why = identities_conflict(ai, bi)
                        if conflict:
                            raise ConfigError(
                                f"{why} save_root: {a.game_id}/{a.host_id} "
                                f"({a_kind}={ai.raw!r} -> {ai.canonical!r}) conflicts with "
                                f"{b.game_id}/{b.host_id} "
                                f"({b_kind}={bi.raw!r} -> {bi.canonical!r}); "
                                "different engines/games must use disjoint save roots"
                            )

        self._path_audit = audit
        # Compatibility summary: one entry per non-empty declared/actual pair.
        self._save_roots = {
            (e.declared_identity or e.actual_identity).canonical: (e.game_id, e.host_id)
            for e in audit
            if (e.declared_identity or e.actual_identity) is not None
        }

    def path_audit(self) -> list[dict[str, Any]]:
        """Serializable save-path diagnostic rows for CLI/preflight/tests."""
        rows: list[dict[str, Any]] = []
        for e in self._path_audit:
            rows.append(
                {
                    "game_id": e.game_id,
                    "host_id": e.host_id,
                    "declared": e.declared,
                    "declared_canonical": (
                        e.declared_identity.canonical if e.declared_identity else None
                    ),
                    "actual": e.actual,
                    "actual_canonical": (
                        e.actual_identity.canonical if e.actual_identity else None
                    ),
                    "verified": e.verified,
                    "status": e.status,
                }
            )
        return rows


def _validate_defaults_shape(defaults: Mapping[str, Any]) -> None:
    platform = _require_dict(defaults.get("platform"), "defaults.platform")
    out = _require_dict(platform.get("output"), "defaults.platform.output")
    for k in ("width", "height"):
        if not _is_plain_int(out.get(k)) or out[k] <= 0:
            raise ConfigError(f"defaults.platform.output.{k} must be positive int")
    for name in ("pointer", "cursor", "input", "exit", "lifecycle"):
        _require_dict(defaults.get(name), f"defaults.{name}")
    pointer = defaults["pointer"]
    _require_number_range(pointer.get("deadzone"), "defaults.pointer.deadzone", 0, 1, upper_open=True)
    _require_number_range(pointer.get("curve_exponent"), "defaults.pointer.curve_exponent", 0, None)
    _require_number_range(pointer.get("max_speed_px_s"), "defaults.pointer.max_speed_px_s", 0, None)
    _require_number_range(pointer.get("dpad_speed_ratio"), "defaults.pointer.dpad_speed_ratio", 0, 1, upper_closed=True)
    _require_number_range(defaults["cursor"].get("hide_after_ms"), "defaults.cursor.hide_after_ms", 0, None)
    _require_number_range(defaults["exit"].get("hold_ms"), "defaults.exit.hold_ms", 0, None)


def _require_number_range(
    value: Any,
    where: str,
    lower: float,
    upper: float | None,
    *,
    upper_open: bool = False,
    upper_closed: bool = False,
) -> None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ConfigError(f"{where} must be numeric")
    if lower is not None and value < lower:
        raise ConfigError(f"{where} must be >= {lower}")
    if upper is not None:
        if upper_open and value >= upper:
            raise ConfigError(f"{where} must be < {upper}")
        if upper_closed and value > upper:
            raise ConfigError(f"{where} must be <= {upper}")


def _validate_game_raw(g: Mapping[str, Any], game_id: str) -> None:
    for k in ("game_id", "default_host", "hosts"):
        if k not in g:
            raise ConfigError(f"games/{game_id}.json: missing {k}")
    if not isinstance(g["default_host"], str) or not g["default_host"]:
        raise ConfigError(f"games/{game_id}.json: default_host must be non-empty string")
    if not isinstance(g["hosts"], dict) or not g["hosts"]:
        raise ConfigError(f"games/{game_id}.json: hosts must be a non-empty object")
    if g["default_host"] not in g["hosts"]:
        raise ConfigError(
            f"games/{game_id}.json: default_host {g['default_host']!r} not present in hosts"
        )
    _reject_forbidden_exec_keys(g, f"games/{game_id}.json")
    for hid, entry in g["hosts"].items():
        if not isinstance(entry, dict):
            raise ConfigError(f"games/{game_id}.json: hosts.{hid} must be an object")
        for req in ("resource_path", "save_root"):
            if req not in entry:
                raise ConfigError(f"games/{game_id}.json: hosts.{hid} missing {req}")
        if "overrides" in entry and not isinstance(entry["overrides"], dict):
            raise ConfigError(f"games/{game_id}.json: hosts.{hid}.overrides must be an object")


def validate_store(store: ConfigStore) -> dict[str, Any]:
    """Re-resolve everything and return a compact validation summary."""
    resolved = list(store.iter_resolved())
    return {
        "schema_version": SCHEMA_VERSION,
        "supported_schema_versions": sorted(SUPPORTED_SCHEMA_VERSIONS),
        "hosts": len(store.hosts),
        "games": len(store.games),
        "resolved_pairs": len(resolved),
        "save_roots": len(store._save_roots),
        "verified_save_roots": sum(1 for e in store._path_audit if e.verified),
        "unverified_save_roots": sum(
            1
            for e in store._path_audit
            if not e.verified and (e.declared is not None or e.actual is not None)
        ),
        "legacy_migrations": len(store.migrations),
    }


def migrate_config_dir(
    source_root: str | Path,
    output_root: str | Path,
    *,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Migrate a config directory (schema v1 -> current v2) to a new directory.

    The source tree is never modified.  Files are read as JSON, migrated in
    memory with :func:`migrate_document`, written as UTF-8 pretty JSON, then the
    output directory is loaded through ConfigStore to prove it is valid.
    """
    src = Path(source_root)
    dst = Path(output_root)
    if not src.is_dir():
        raise ConfigError(f"config source is not a directory: {src}")
    if src.resolve() == dst.resolve():
        raise ConfigError("migration output must be a different directory than source")
    if dst.exists():
        if not dst.is_dir():
            raise ConfigError(f"migration output exists and is not a directory: {dst}")
        if any(dst.iterdir()) and not overwrite:
            raise ConfigError(
                f"migration output directory is not empty: {dst}; pass overwrite=True to replace its JSON files"
            )
        if overwrite:
            # Only replace files owned by the config layout; never delete other content.
            for sub in (dst / "hosts", dst / "games"):
                if sub.exists():
                    for p in sub.glob("*.json"):
                        p.unlink()
            for p in dst.glob("*.json"):
                p.unlink()
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "hosts").mkdir(exist_ok=True)
    (dst / "games").mkdir(exist_ok=True)

    written: list[str] = []
    migrated_from_1 = 0
    files: list[tuple[Path, Path]] = []
    files.append((src / "defaults.json", dst / "defaults.json"))
    for sub in ("hosts", "games"):
        for p in sorted((src / sub).glob("*.json")):
            files.append((p, dst / sub / p.name))
    for sp, dp in files:
        raw = _load_json(sp)
        old_ver = raw.get("schema_version") if isinstance(raw, dict) else None
        doc = migrate_document(raw, str(sp))
        if old_ver == 1:
            migrated_from_1 += 1
        dp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        written.append(str(dp.relative_to(dst)).replace("\\", "/"))

    store = ConfigStore(dst)
    summary = validate_store(store)
    summary.update(
        {
            "migrated_files": len(written),
            "migrated_from_v1": migrated_from_1,
            "output_root": str(dst),
            "files": sorted(written),
        }
    )
    return summary
