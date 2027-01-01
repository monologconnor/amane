# fork-assets

这个目录会随 fork 镜像一起构建，并由 `docker-entrypoint.sh` 在容器启动时补进挂载的
`data` 目录：

- `fork-assets/realesrgan/models/amane-poster.{param,bin}` →
  `data/tools/realesrgan/linux-<arch>/models/`

注入只在目标文件不存在时进行，不会覆盖 `data` 里已有的模型与配置。升级随镜像携带的
模型时，删除 `data` 中对应文件后重启容器即可重新注入。

自研来源插件**不再内置在 Amane 镜像中**，统一从
[amane-plugins Releases](https://github.com/monologconnor/amane-plugins/releases)
下载 zip，在 Amane 的「设置 → 插件」里手动安装。镜像保留 `zxing-cpp` 依赖供
`monocon.amazon_poster` 插件使用。

插件的个人运行数据（如 `state.json`、密码、`config.toml`）不在仓库和镜像中，需要在
NAS 上单独配置或迁移。
