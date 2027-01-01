"""Fork 镜像 entrypoint 的资产注入行为: 只补缺失文件, 不覆盖 data 中已有内容."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("sh") is None, reason="shell entrypoint is POSIX only")
def test_docker_entrypoint_seeds_missing_assets_only(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    assets = tmp_path / "assets"
    plugin_src = assets / "plugins-src" / "monocon.amazon_poster"
    plugin_src.mkdir(parents=True)
    (plugin_src / "plugin.py").write_text("# plugin\n", encoding="utf-8")
    model_src = assets / "fork-assets" / "realesrgan" / "models"
    model_src.mkdir(parents=True)
    (model_src / "amane-poster.param").write_text("param\n", encoding="utf-8")
    (model_src / "amane-poster.bin").write_bytes(b"bin")

    data = tmp_path / "data"
    env = os.environ | {"AMANE_ASSET_ROOT": str(assets), "AMANE_DATA_DIR": str(data)}
    script = repo_root / "fork-assets" / "docker-entrypoint.sh"

    subprocess.run(["sh", str(script), "true"], env=env, check=True, capture_output=True)
    seeded_plugin = data / "plugins" / "sources" / "monocon.amazon_poster" / "plugin.py"
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}.get(
        os.uname().machine, os.uname().machine
    )
    seeded_model = data / "tools" / "realesrgan" / f"linux-{arch}" / "models"
    assert seeded_plugin.read_text(encoding="utf-8") == "# plugin\n"
    assert (seeded_model / "amane-poster.param").is_file()
    assert (seeded_model / "amane-poster.bin").read_bytes() == b"bin"

    # 用户在 data 里已有的文件不被覆盖.
    marker = seeded_plugin.parent / "custom.txt"
    marker.write_text("keep\n", encoding="utf-8")
    (seeded_model / "amane-poster.param").write_text("user-param\n", encoding="utf-8")
    subprocess.run(["sh", str(script), "true"], env=env, check=True, capture_output=True)
    assert marker.read_text(encoding="utf-8") == "keep\n"
    assert (seeded_model / "amane-poster.param").read_text(encoding="utf-8") == "user-param\n"
