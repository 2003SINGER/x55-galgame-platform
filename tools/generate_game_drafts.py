#!/usr/bin/env python3
"""Generate 76 draft game records from local snapshots + audit records.

Important: these are DRAFTS, not runtime-valid config files.  Unknown paths and
unimplemented host capabilities are explicitly marked; nothing here is a
claim that the current X55 device matches the local snapshot.  The generated
tree is `drafts/` and is never loaded by ConfigStore.

Sources (all read-only, local Windows copies):
  * x55-deploy-stage/entries/gamelist.xml      titles/menu paths
  * pad-v1/entries/*.sh                         old entry snapshot
  * pad-v1/frontend-audit-2026-12-19.md         route counts / actual path model
  * summer-diagnose/.../yuris-kernel-port.prod.sh  current YU-RIS key→ROOT map
  * pad-v1/renpy-batch/run.sh                   Ren'Py game/savedir mapping
  * pad-v1/majiro-test/x55-majiro-run.py        Majiro resource base
  * HANDOFF.md                                  current YU 16 list (holy-maid removed, byoutou-r added)
"""
from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
X55 = ROOT.parent
GAMELIST = X55 / "x55-deploy-stage" / "entries" / "gamelist.xml"
OLD_ENTRIES = X55 / "pad-v1" / "entries"
YU_PROD = X55 / "summer-diagnose" / "yuris-x55-ab-20261220" / "yuris-kernel-port.prod.sh"
RENPY_RUN = X55 / "pad-v1" / "renpy-batch" / "run.sh"
MAJIRO_RUN = X55 / "pad-v1" / "majiro-test" / "x55-majiro-run.py"
DRAFTS = ROOT / "drafts"

ROUTE_TO_HOST = {
    "aether": "aether",
    "artemis": "artemis-compat",
    "yuris": "yuris",
    "renpy": "renpy",
    "alicehub": "alicehub",
    "majiro": "majiro",
    "siglus": "siglus",
    "mkxp": "mkxp-z",
    "mz": "rpgmaker-mz",
    "portmaster": "portmaster",
}
RUNTIME_HOSTS = {"aether", "artemis-compat"}

# Current YU-RIS key -> old entry stem, derived from HANDOFF "全部16作" + prod launcher keys.
YU_CURRENT = {
    "summer-lock": "summer-lock-native",
    "oniyome": "oniyome-native",
    "restless-sheep": "yuris-restless-sheep",
    "woolly-eyes": "yuris-woolly-eyes",
    "eroge-hd": "yuris-eroge-hd",
    "rinjin": "yuris-rinjin",
    "aikagi-1": "yuris-aikagi-1",
    "aikagi-afterdays": "yuris-aikagi-afterdays",
    "aikagi-append": "yuris-aikagi-append",
    "byoutou-1": "yuris-byoutou-1",
    "byoutou-2": "yuris-byoutou-2",
    "byoutou-3": "yuris-byoutou-3",
    "byoutou-r": "yuris-byoutou-r",
    "deaddays": "yuris-deaddays",
    "erovoice": "yuris-erovoice",
    "fraternite": "yuris-fraternite",
}
NEW_YU_ENTRY = "yuris-byoutou-r"
NEW_YU_TITLE = "病房轶事／搾精病棟R"
RENPY_BATCH_IDS = {
    "discipline", "discipline-ls", "heartwork", "walpurgis", "sugarmama", "succumama"
}
RENPY_TF2_IDS = {"cleavage", "dominance", "lewdness", "marina-2", "pa"}


def parse_gamelist() -> dict[str, dict[str, str]]:
    root = ET.parse(GAMELIST).getroot()
    out: dict[str, dict[str, str]] = {}
    for g in root.findall("game"):
        path = (g.findtext("path") or "").strip()
        if not path.startswith("./") or not path.endswith(".sh"):
            continue
        stem = path[2:-3]
        out[stem] = {"title": (g.findtext("name") or stem).strip(), "menu_path": path}
    return out


def classify_old_entries() -> dict[str, list[str]]:
    routes: dict[str, list[str]] = defaultdict(list)
    for f in sorted(OLD_ENTRIES.glob("*.sh")):
        s = f.read_text(encoding="utf-8", errors="replace")
        if "artemis/launch-direct.sh" in s:
            route = "aether"
        elif "renpy-batch/run.sh" in s:
            route = "renpy"
        elif "alicehub" in s:
            route = "alicehub"
        elif "majiro" in s:
            route = "majiro"
        elif "siglus" in s:
            route = "siglus"
        elif "mkxp-z" in s:
            route = "mkxp"
        elif "launch-mz.sh" in s:
            route = "mz"
        elif "runemu.sh" in s:
            route = "portmaster"
        elif "yuris" in s:
            route = "yuris"
        else:
            route = "other"
        routes[route].append(f.stem)
    return {k: sorted(v) for k, v in routes.items()}


def parse_yu_roots() -> dict[str, str]:
    text = YU_PROD.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"^D=(.+)$", text, re.M)
    if not m:
        raise RuntimeError("cannot parse D= from YU prod launcher")
    d = m.group(1).strip()
    roots: dict[str, str] = {}
    # key line then ROOT=... on following line in the prod script
    for km in re.finditer(r"^\s{2}([a-z0-9-]+)\)\s*$", text, re.M):
        key = km.group(1)
        tail = text[km.end() : km.end() + 300]
        rm = re.search(r'ROOT=("?)([^";\n]+)\1', tail)
        if rm:
            roots[key] = rm.group(2).replace("$D", d)
    if set(roots) != set(YU_CURRENT):
        raise RuntimeError(f"YU prod keys mismatch: parsed={sorted(roots)}")
    return roots


def old_entry_path(stem: str) -> Path:
    return OLD_ENTRIES / f"{stem}.sh"


def quoted_arg_after(script: str, needle: str) -> str | None:
    m = re.search(re.escape(needle) + r'"?\s+"([^"]+)"', script)
    return m.group(1) if m else None


def build_records() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    names = parse_gamelist()
    old_routes = classify_old_entries()
    yu_roots = parse_yu_roots()
    old_yu_set = set(old_routes.get("yuris", []))
    current_sets: dict[str, list[str]] = defaultdict(list)

    # Aether 35: old launch-direct entries minus aikagi-2/3 (now artemis-compat)
    for stem in old_routes["aether"]:
        if stem not in ("aikagi-2", "aikagi-3"):
            current_sets["aether"].append(stem)
    current_sets["artemis"] = ["aikagi-2", "aikagi-3"]
    # YU-RIS current 16 (holy-maid removed, byoutou-r added)
    for key, stem in YU_CURRENT.items():
        current_sets["yuris"].append(stem)
    for route in ("renpy", "alicehub", "majiro", "siglus", "mkxp", "mz", "portmaster"):
        current_sets[route] = list(old_routes.get(route, []))

    all_stems = [stem for route in ROUTE_TO_HOST for stem in current_sets.get(route, [])]
    if len(all_stems) != 76 or len(set(all_stems)) != 76:
        raise RuntimeError(f"expected 76 unique games, got {len(all_stems)} / {len(set(all_stems))}")
    if "scan-ons-rpgm" in all_stems:
        raise RuntimeError("scanner tool must not be in game drafts")
    if "yuris-holy-maid" in all_stems:
        raise RuntimeError("removed holy-maid must not be in current game drafts")
    if NEW_YU_ENTRY not in current_sets["yuris"]:
        raise RuntimeError("byoutou-r missing")

    records: list[dict[str, Any]] = []
    for route, stems in current_sets.items():
        host = ROUTE_TO_HOST[route]
        for stem in sorted(stems):
            title = names.get(stem, {}).get("title")
            if title is None:
                if stem == NEW_YU_ENTRY:
                    title = NEW_YU_TITLE
                else:
                    raise RuntimeError(f"no gamelist title for current game {stem}")
            evidence: list[str] = [
                f"frontend-audit-2026-12-19.md (route={route}, host={host}, global 77 XML=77 scripts incl scanner; 76 games after audit)",
            ]
            unknowns: list[str] = [
                "save_root: not chosen for production; no engine write observation on current X55",
                "save_root_actual: null (unverified)",
                "current X55 entry/resource hash not re-read during this offline v1.1 pass",
            ]
            resource_path: str | None = None
            resource_status = "unknown_not_verified"
            save_candidate: str | None = None
            save_candidate_status = "unknown"
            if route == "aether":
                script = old_entry_path(stem).read_text(encoding="utf-8", errors="replace")
                cand = quoted_arg_after(script, "launch-direct.sh")
                if not cand:
                    raise RuntimeError(f"cannot parse Aether resource path for {stem}")
                resource_path = cand
                resource_status = "candidate_from_local_entry_snapshot_pending_x55_reverify"
                evidence.append(f"pad-v1/entries/{stem}.sh (old entry snapshot; current audit says Aether launch-direct path is still in use)")
            elif route == "artemis":
                resource_path = None
                resource_status = "unknown_current_artemis_launcher_args_not_in_local_snapshot"
                evidence.append(f"pad-v1/entries/{stem}.sh old snapshot points at Aether launch-direct; current artemis-compat launch args/pack not present locally")
                unknowns.append("resource_path: artemis-compat launch arg/pack mapping not in local snapshot")
            elif route == "yuris":
                # reverse key from stem
                key = next(k for k, v in YU_CURRENT.items() if v == stem)
                resource_path = yu_roots[key]
                resource_status = "candidate_from_local_prod_launcher_key_root_map_pending_x55_reverify"
                evidence.append(f"summer-diagnose/yuris-x55-ab-20261220/yuris-kernel-port.prod.sh key={key} -> ROOT")
                evidence.append("HANDOFF.md (current YU-RIS 16 list; holy-maid removed, byoutou-r added)")
            elif route == "renpy":
                if stem in RENPY_BATCH_IDS:
                    resource_path = f"/storage/x55-port-tests/renpy-batch/{stem}"
                    save_candidate = f"/storage/x55-port-tests/renpy-batch/saves/{stem}"
                    evidence.append("pad-v1/renpy-batch/run.sh case batch ids")
                elif stem == "infection":
                    resource_path = "/storage/x55-port-tests/infection"
                    save_candidate = "/storage/x55-port-tests/infection-saves"
                    evidence.append("pad-v1/renpy-batch/run.sh case infection")
                elif stem in RENPY_TF2_IDS:
                    resource_path = f"/storage/x55-tf2/x55-tf2-games/renpy/{stem}"
                    save_candidate = f"{resource_path}/saves"
                    evidence.append("pad-v1/renpy-batch/run.sh default branch with TF2 existence check")
                else:
                    raise RuntimeError(f"unexpected Ren'Py id {stem}")
                resource_status = "candidate_from_local_run_sh_play_mapping_pending_x55_reverify"
                save_candidate_status = "candidate_from_local_run_sh_savedir_arg_pending_engine_verify"
                evidence.append(f"pad-v1/entries/{stem}.sh old snapshot passes play mode to renpy-batch/run.sh")
            elif route == "majiro":
                resource_path = "/storage/x55-port-tests/majiro-test/game"
                resource_status = "candidate_from_local_runner_base_game_pending_x55_reverify"
                evidence.append("pad-v1/majiro-test/x55-majiro-run.py passes base/'game' to x55-majiro-player.py")
            elif route == "mz":
                script = old_entry_path(stem).read_text(encoding="utf-8", errors="replace")
                cand = quoted_arg_after(script, "launch-mz.sh")
                if not cand:
                    raise RuntimeError(f"cannot parse MZ resource path for {stem}")
                resource_path = cand
                resource_status = "candidate_from_local_entry_snapshot_pending_x55_reverify"
                evidence.append(f"pad-v1/entries/{stem}.sh old snapshot launch-mz.sh arg")
            elif route == "portmaster":
                script = old_entry_path(stem).read_text(encoding="utf-8", errors="replace")
                cand = quoted_arg_after(script, "runemu.sh")
                if not cand:
                    raise RuntimeError(f"cannot parse PortMaster target for {stem}")
                resource_path = cand
                resource_status = "candidate_from_local_entry_snapshot_pending_x55_reverify"
                evidence.append(f"pad-v1/entries/{stem}.sh old snapshot runemu.sh target; lifecycle=runemu known there")
            elif route == "alicehub":
                script = old_entry_path(stem).read_text(encoding="utf-8", errors="replace")
                m = re.search(r"exec\s+(\S+)\s+(\S+)", script)
                evidence.append(f"pad-v1/entries/{stem}.sh old snapshot calls {m.group(1) if m else 'alicehub entry'} {m.group(2) if m else ''}".strip())
                unknowns.append("resource_path: alicehub runner/base mapping not available locally")
            elif route == "siglus":
                evidence.append(f"pad-v1/entries/{stem}.sh old snapshot calls siglus/run.sh {stem} play; actual run.sh not in local snapshot")
                unknowns.append("resource_path: siglus/run.sh mapping not available locally")
            elif route == "mkxp":
                evidence.append(f"pad-v1/entries/{stem}.sh old snapshot calls mkxp-z/start.sh with key {stem}; start.sh not in local snapshot")
                unknowns.append("resource_path: mkxp-z/start.sh mapping not available locally")
            else:
                raise RuntimeError(route)

            host_capability = (
                "runtime_host_config_present_offline_simulation_only"
                if host in RUNTIME_HOSTS
                else "host_not_yet_modeled_unknown"
            )
            if host not in RUNTIME_HOSTS:
                unknowns.append(f"host capability for {host}: no config/host entry yet (lifecycle/input_mode/exit_method unverified)")
            if resource_path is None:
                unknowns.append("resource_path: null (unknown; do not guess)")
            else:
                unknowns.append("resource_path is a local-snapshot candidate, not re-verified on current X55")

            records.append(
                {
                    "draft_schema_version": 1,
                    "status": "draft_unverified",
                    "target_schema_version": 2,
                    "game_id": stem,
                    "name": title,
                    "menu_path": names.get(stem, {}).get("menu_path", f"./{stem}.sh"),
                    "entry_script": f"entries/{stem}.sh",
                    "route": route,
                    "proposed_host": host,
                    "host_capability_status": host_capability,
                    "resource_path": resource_path,
                    "resource_path_status": resource_status,
                    "save_root": None,
                    "save_root_candidate": save_candidate,
                    "save_root_candidate_status": save_candidate_status,
                    "save_root_actual": None,
                    "save_root_status": "unknown",
                    "unknowns": unknowns,
                    "evidence": evidence,
                }
            )

    records.sort(key=lambda r: (r["route"], r["game_id"]))
    counts = Counter(r["route"] for r in records)
    host_counts = Counter(r["proposed_host"] for r in records)
    metadata = {
        "generated_by": "tools/generate_game_drafts.py",
        "total_games": len(records),
        "excluded": ["scan-ons-rpgm (scanner tool, not a game)", "yuris-holy-maid (removed from current 16 YU-RIS entries)"],
        "added": [NEW_YU_ENTRY],
        "route_counts": dict(sorted(counts.items())),
        "host_counts": dict(sorted(host_counts.items())),
        "resource_path_known": sum(1 for r in records if r["resource_path"] is not None),
        "resource_path_unknown": sum(1 for r in records if r["resource_path"] is None),
        "save_root_known": 0,
        "save_root_actual_verified": 0,
        "runtime_host_present_games": sum(1 for r in records if r["host_capability_status"].startswith("runtime_host_config_present")),
        "runtime_host_absent_games": sum(1 for r in records if r["host_capability_status"] == "host_not_yet_modeled_unknown"),
        "audit_counts": {"aether": 35, "artemis": 2, "yuris": 16, "renpy": 12, "alicehub": 4, "majiro": 1, "siglus": 1, "mkxp": 2, "mz": 1, "portmaster": 2},
        "notes": [
            "All save_root/save_root_actual fields are unknown/null in drafts; no write clearance exists.",
            "resource_path candidates come from local snapshots/launcher copies; none was re-read from X55 in this pass.",
            "Routes without config/hosts entries have host capabilities marked unknown/unimplemented.",
            "Drafts are not loaded by ConfigStore; promoting a game requires a real host config, verified resource path, and explicit save_root/save_root_actual evidence.",
        ],
    }
    return records, metadata


def write_drafts(records: list[dict[str, Any]], metadata: dict[str, Any]) -> None:
    games_dir = DRAFTS / "games"
    games_dir.mkdir(parents=True, exist_ok=True)
    for old in games_dir.glob("*.json"):
        old.unlink()
    for r in records:
        (games_dir / f"{r['game_id']}.json").write_text(
            json.dumps(r, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    (DRAFTS / "MANIFEST.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    # Human-readable summary
    route_label = {
        "aether": "Aether (aether)", "artemis": "Artemis compat (artemis-compat)",
        "yuris": "YU-RIS (yuris)", "renpy": "Ren'Py (renpy)", "alicehub": "AliceHub (alicehub)",
        "majiro": "Majiro (majiro)", "siglus": "Siglus (siglus)", "mkxp": "mkxp-z (mkxp-z)",
        "mz": "RPG Maker MZ (rpgmaker-mz)", "portmaster": "PortMaster (portmaster)",
    }
    res_known = Counter(r["route"] for r in records if r["resource_path"] is not None)
    res_unknown = Counter(r["route"] for r in records if r["resource_path"] is None)
    lines = [
        "# 76 款现有游戏配置草案（v1.1）",
        "",
        "> **全部是未验证草案**。不写入运行时 `config/`，不被 `ConfigStore` 加载；`save_root`/`save_root_actual` 全部为 `null`（未知），没有任何写档许可。",
        "",
        "生成器：`tools/generate_game_drafts.py`；机器清单见 [MANIFEST.json](MANIFEST.json)；每款一条 `games/<game_id>.json`。",
        "",
        "## 路由分布（与 frontend-audit-2026-12-19 一致）",
        "",
        "| 路由 | 草案数 | proposed_host | 运行时 host 配置 | resource_path 候选 | resource_path 未知 |",
        "|---|---:|---|---|---:|---:|",
    ]
    for route in ("aether", "artemis", "yuris", "renpy", "alicehub", "majiro", "siglus", "mkxp", "mz", "portmaster"):
        lines.append(
            f"| {route_label[route]} | {metadata['route_counts'].get(route, 0)} | `{ROUTE_TO_HOST[route]}` | "
            f"{'有（离线模拟）' if ROUTE_TO_HOST[route] in RUNTIME_HOSTS else '**无（未知）**'} | "
            f"{res_known.get(route, 0)} | {res_unknown.get(route, 0)} |"
        )
    lines += [
        f"| **合计** | **{metadata['total_games']}** | | 2 个 host | **{metadata['resource_path_known']}** | **{metadata['resource_path_unknown']}** |",
        "",
        "## 来源与边界",
        "",
        "- 标题/菜单路径：`x55-deploy-stage/entries/gamelist.xml`（本地快照，77 项含扫描工具，缺新 `byoutou-r`）。",
        "- 路由分布：`pad-v1/frontend-audit-2026-12-19.md` 的 77 XML=77 scripts 统计；当前 76 游戏不含 scanner。",
        "- YU-RIS 16 当前名单：`HANDOFF.md`（移除 holy-maid，新增 yuris-byoutou-r）；resource 候选来自 `summer-diagnose/yuris-x55-ab-20261220/yuris-kernel-port.prod.sh` 的 key→ROOT。",
        "- Aether/MZ/PortMaster 的 resource 候选来自 `pad-v1/entries/*.sh` **旧快照**；Ren'Py 来自 `pad-v1/renpy-batch/run.sh`（含 savedir 候选）；Majiro 来自 `pad-v1/majiro-test/x55-majiro-run.py`。",
        "- artemis-compat 两款、AliceHub、Siglus、mkxp-z 的 resource 路径无法从本地快照可靠确认，保持 `null` + 原因。",
        "- 除 aether/artemis-compat 外，其余路由只有草案 host 标识（yuris/renpy/...），**尚无运行时 host 能力配置**；lifecycle/input_mode/exit_method 等明确标 unknown，禁止从旧脚本推断为已验证能力。",
        "- 所有草案都带 `unknowns` 与 `evidence`；resource 候选状态均含 `pending_x55_reverify`，不是实机核实结论。",
        "",
        "## 为什么不能直接改名进 config/games",
        "",
        "1. 运行时 `config/games` 要求非空 `resource_path` 与明确 `host` 配置；草案里 null/未建模 host 必须先在 X55 只读审计中确认。",
        "2. `save_root` 是逻辑声明，真正能否写档需要 `save_root_actual` 观测并与声明一致（v2 校验）；草案全部未观测。",
        "3. 不同引擎的 host 能力（lifecycle、input_mode、exit_method）必须单独建模并实机验证；不得把草案里的 proposed_host 当成已可启动。",
    ]
    (DRAFTS / "SUMMARY.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    records, metadata = build_records()
    write_drafts(records, metadata)
    print(json.dumps({k: metadata[k] for k in ("total_games", "route_counts", "resource_path_known", "resource_path_unknown", "runtime_host_present_games", "runtime_host_absent_games")}, ensure_ascii=False, indent=2))
