#!/bin/sh
# Fork 镜像启动时把随镜像打包的超分模型补进已挂载的 data 目录.
# 只添加缺失文件, 不覆盖用户已有的模型与配置.
set -eu

asset_root="${AMANE_ASSET_ROOT:-/app}"
data_dir="${AMANE_DATA_DIR:-/data}"

# 随镜像打包的超分模型: 按容器架构放到 SR 查找模型的位置.
models_src="$asset_root/fork-assets/realesrgan/models"
if [ -d "$models_src" ]; then
    machine=$(uname -m)
    case "$machine" in
        amd64|x86_64) arch=x86_64 ;;
        arm64|aarch64) arch=aarch64 ;;
        *) arch=$machine ;;
    esac
    models_dest="$data_dir/tools/realesrgan/linux-$arch/models"
    for src in "$models_src"/*; do
        [ -f "$src" ] || continue
        target="$models_dest/$(basename "$src")"
        if [ ! -e "$target" ]; then
            mkdir -p "$models_dest"
            cp "$src" "$target"
            echo "seeded bundled model: $(basename "$src")"
        fi
    done
fi

exec "$@"
