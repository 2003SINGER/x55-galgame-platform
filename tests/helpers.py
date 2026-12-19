"""Small test helpers: copy the bundled config into a temp sandbox."""
from __future__ import annotations

import contextlib
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterator

ROOT = Path(__file__).resolve().parent.parent
BUNDLED_CONFIG = ROOT / "config"


@contextlib.contextmanager
def temp_config() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="x55-platform-test-") as d:
        dest = Path(d) / "config"
        shutil.copytree(BUNDLED_CONFIG, dest)
        yield dest


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj: Any) -> None:
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def mutate_json(path: Path, fn: Any) -> Any:
    obj = read_json(path)
    fn(obj)
    write_json(path, obj)
    return obj
