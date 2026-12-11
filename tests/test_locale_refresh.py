"""A catalogue edited on disk reaching a running bot without a reload.

``utils.locales`` caches every catalogue, and a cog captures its table at import
time. The contract this test pins down is that a file saved in place is served by
the next reply, with no restart and no cog reload, and that the watcher reports
when there is nothing new.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
sys.path.insert(0, str(SRC))


def _write_package(root: Path, catalogues: dict[str, dict[str, Any]]) -> str:
    package = root / "locale_refresh_pkg"
    (package / "locales").mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    for lang, data in catalogues.items():
        (package / "locales" / f"{lang}.json").write_text(
            json.dumps(data, ensure_ascii=False), encoding="utf-8"
        )
    sys.path.insert(0, str(root))
    importlib.invalidate_caches()
    sys.modules.pop(package.name, None)
    return package.name


@pytest.fixture()
def package(tmp_path):
    """A four-language package, cleaned up so no other test sees it."""
    catalogues = {
        "en": {"messages": {"hello": "Hello", "bye": "Bye"}},
        "de": {"messages": {"hello": "Hallo", "bye": "Tschüss"}},
        "es": {"messages": {"hello": "Hola", "bye": "Adiós"}},
        "fr": {"messages": {"hello": "Salut", "bye": "Au revoir"}},
    }
    name = _write_package(tmp_path, catalogues)
    yield name, catalogues
    from utils.locales import reload_locales

    reload_locales()
    sys.path = [entry for entry in sys.path if entry != str(tmp_path)]
    sys.modules.pop(name, None)


def test_an_edit_on_disk_reaches_a_running_table(package):
    """A translator saves a file; the cog's table follows, with no restart."""
    from utils.locales import load_locales, locales_path, refresh_from_disk

    name, _catalogues = package
    table = load_locales(name, "messages")
    assert table["de"]["hello"] == "Hallo"

    path = locales_path(name) / "de.json"
    path.write_text(json.dumps({"messages": {"hello": "Servus"}}), encoding="utf-8")
    stamp = time.time() + 5
    os.utime(path, (stamp, stamp))  # a fresh mtime whatever the clock resolution

    assert refresh_from_disk() is True
    assert table["de"]["hello"] == "Servus"
    # The key the editor left out is served in English, like a missing page key.
    assert table["de"]["bye"] == "Bye"
    # Nothing changed since, so the watcher has nothing to do.
    assert refresh_from_disk() is False


