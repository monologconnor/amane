# fork-assets

这个目录与 `plugins-src/` 里的文件会随 fork 镜像一起构建，并由
`docker-entrypoint.sh` 在容器启动时补进挂载的 `data` 目录：

- `plugins-src/<id>/plugin.py` → `data/plugins/sources/<id>/plugin.py`
- `fork-assets/realesrgan/models/amane-poster.{param,bin}` →
  `data/tools/realesrgan/linux-<arch>/models/`

注入只在目标文件不存在时进行，不会覆盖 `data` 里已有的插件版本、模型、配置或运行状态。
升级随镜像携带的插件/模型时，删除 `data` 中对应文件后重启容器即可重新注入。

当前随镜像携带的来源插件：

- `monocon.amazon_poster`
- `monocon.db_online`
- `monocon.dmm_wayback`
- `monocon.javdb_api`
- `monocon.shirouto_actor`
- `monocon.uncensored_gallery`
- `nas.local`（播放源）

插件的个人运行数据（如 `state.json`、密码、`config.toml`）不在仓库和镜像中，需要在
NAS 上单独配置或迁移。
