#!/usr/bin/env python3
"""Compile/run the C++ input-policy reference against spec/shared_vectors.json.

Requires a local C++17 compiler (tested with MinGW g++ on Windows).  No X55 or
WSL access, no game launch; purely local compile/run of a small test harness.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CPP_SRC = ROOT / "cpp" / "tests" / "shared_vector_runner.cpp"
CPP_INCLUDE = ROOT / "cpp" / "include"
VECTORS_JSON = ROOT / "spec" / "shared_vectors.json"
VECTORS_TSV = ROOT / "spec" / "shared_vectors.tsv"


def find_compiler(explicit: str | None = None) -> str | None:
    if explicit:
        return explicit
    env = shutil.which("g++")
    if env:
        return env
    for name in ("clang++", "cl"):
        found = shutil.which(name)
        if found:
            return found
    return None


def parse_cpp_output(text: str) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    cur: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("CASE "):
            cur = line[5:].strip()
            out[cur] = {}
        elif line == "END":
            cur = None
        elif cur is not None and "=" in line:
            k, v = line.split("=", 1)
            out[cur][k.strip()] = float(v)
    return out


def compare_cpp(cpp: dict[str, dict[str, float]], vector_doc: dict[str, Any]) -> list[dict[str, Any]]:
    mismatches: list[dict[str, Any]] = []
    for case in vector_doc["cases"]:
        name = case["name"]
        got = cpp.get(name)
        if got is None:
            mismatches.append({"case": name, "field": "<case>", "expected": "present", "got": "missing"})
            continue
        for field, expected in case["expected"].items():
            tol = float(case.get("tolerance", {}).get(field, 0.0))
            actual = got.get(field)
            if actual is None or abs(actual - float(expected)) > tol + 1e-12:
                mismatches.append(
                    {"case": name, "field": field, "expected": expected, "got": actual, "tolerance": tol}
                )
    return mismatches


def run_parity(
    build_dir: str | Path | None = None,
    compiler: str | None = None,
    *,
    keep: bool = False,
) -> dict[str, Any]:
    cc = find_compiler(compiler)
    result: dict[str, Any] = {
        "ok": False,
        "compiler": cc,
        "cases": 0,
        "mismatches": [],
    }
    if cc is None:
        result["error"] = "no local C++17 compiler found (g++/clang++)"
        return result
    if not VECTORS_JSON.exists() or not VECTORS_TSV.exists():
        raise FileNotFoundError("spec vectors missing; run tools/generate_shared_vectors.py")
    if build_dir is None:
        td = tempfile.TemporaryDirectory(prefix="x55-cpp-parity-")
        build = Path(td.name)
    else:
        build = Path(build_dir)
        build.mkdir(parents=True, exist_ok=True)
        td = None
    try:
        exe = build / ("shared_vector_runner.exe" if sys.platform == "win32" else "shared_vector_runner")
        cmd = [cc, "-std=c++17", "-O2", "-Wall", "-Wextra", "-I", str(CPP_INCLUDE), str(CPP_SRC), "-o", str(exe)]
        if sys.platform == "win32":
            # MinGW DLL search can be fragile depending on PATH/cwd; static runtime
            # keeps the parity check reproducible from any checkout.
            cmd += ["-static-libgcc", "-static-libstdc++"]
        cp = subprocess.run(cmd, cwd=str(ROOT), text=True, capture_output=True, timeout=120)
        result["compile_command"] = cmd
        result["compile_returncode"] = cp.returncode
        if cp.returncode != 0:
            result["error"] = "compile failed"
            result["stderr"] = cp.stderr
            return result
        run = subprocess.run([str(exe), str(VECTORS_TSV)], cwd=str(ROOT), text=True, capture_output=True, timeout=120)
        result["run_returncode"] = run.returncode
        if run.returncode != 0:
            result["error"] = "runner failed"
            result["stderr"] = run.stderr
            return result
        vector_doc = json.loads(VECTORS_JSON.read_text(encoding="utf-8"))
        cpp = parse_cpp_output(run.stdout)
        mismatches = compare_cpp(cpp, vector_doc)
        result["cases"] = len(cpp)
        result["expected_cases"] = len(vector_doc["cases"])
        result["mismatches"] = mismatches
        result["ok"] = (len(cpp) == len(vector_doc["cases"]) and not mismatches)
        return result
    finally:
        if td is not None and not keep:
            td.cleanup()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--compiler", default=None)
    p.add_argument("--build-dir", default=None)
    args = p.parse_args(argv)
    result = run_parity(build_dir=args.build_dir, compiler=args.compiler, keep=bool(args.build_dir))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
