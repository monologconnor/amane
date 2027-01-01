"""Fork 自带来源插件全部可被插件管理器正常加载."""

from __future__ import annotations

import shutil
from pathlib import Path

from amane.plugins.manager import PluginManager

_EXPECTED_FILM_PLUGINS = {
    "monocon.amazon_poster",
    "monocon.db_online",
    "monocon.dmm_wayback",
    "monocon.javdb_api",
    "monocon.shirouto_actor",
    "monocon.uncensored_gallery",
}
_EXPECTED_PLAYBACK_PLUGINS = {"nas.local"}


def test_bundled_fork_plugins_load(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    sources = repo_root / "plugins-src"
    for src in sorted(sources.iterdir()):
        if (src / "plugin.py").is_file():
            shutil.copytree(
                src,
                tmp_path / "plugins" / "sources" / src.name,
                ignore=shutil.ignore_patterns("__pycache__"),
            )

    manager = PluginManager.discover(tmp_path)

    assert manager.failures == ()
    assert {p for p in manager.plugin_ids() if manager.has_film_plugin(p)} == _EXPECTED_FILM_PLUGINS
    assert {p for p in manager.plugin_ids() if manager.has_playback_plugin(p)} == _EXPECTED_PLAYBACK_PLUGINS
    amazon = manager.descriptor("monocon.amazon_poster")
    assert amazon is not None and amazon.version == "0.6.0"
    wayback = manager.descriptor("monocon.dmm_wayback")
    assert wayback is not None and wayback.version == "0.1.13"
