# 来源插件

补充性质的单一元数据来源，从主程序移出，按插件形式安装。两个插件各自内部组合了多个站点。

## 插件

### `monocon.shirouto_actor` — 出演者名

补上被隐藏或被厂牌改名前的出演者名。依次尝试两个站，命中即返回：

| 站点 | 覆盖 | 说明 |
|---|---|---|
| av-wiki.net | 有码 + 素人 | 按番号揭晓艺名；无码番号不收录 |
| shiroutoname.com | 素人 | 只收素人系厂牌（MGS / FANZA），与 av-wiki 互补 |

有的有码片同样隐藏演员名，所以这个来源也覆盖 `censored`，不只是素人。

### `monocon.uncensored_gallery` — 整组剧照

厂商官网往往只公开少数剧照样本（カリビアンコム 只给 5 张），这三个 affiliate 站给整组。
三个站的番号形态互不重叠，按形态选中对应站：

| 站点 | 厂牌 | 番号形态 |
|---|---|---|
| show-channel.net | カリビアンコム | `MMDDYY-NNN` |
| guide-channel.net | HEYZO | `HEYZO-NNNN` |
| show-channel.com | 一本道 | `MMDDYY_NNN` |

### `monocon.amazon_poster` — 高清海报

补足 DMM 早期作品只有 147x200 的海报。DMM 的 `pl` 是包装展开图（含背面与条码），裁不出海报，
而 amazon 的商品主图往往是同款设计的清晰版。

定位分两步，优先用条码：

| 步骤 | 说明 |
|---|---|
| 读条码 | 从 `pl` 图读 EAN-13；近年作品 `pl` 有 2184x1468，密度足够 |
| 回退检索 | 条码读不出时（早期作品只有 800x539，条码仅 1.2 像素/模块）改按「演员名 + 标题」检索 |

候选一律用颜色直方图与已有封面比对确认。不用感知哈希：amazon 给的是包装图、DMM 的是竖版海报，
构图不同像素级指纹对不上；而同一部片的配色分布一致，实测正确答案 0.07-0.11、无关候选 0.28 起。

条码路径天然不会混淆：每个 JAN 精确对应唯一商品。标题回退路径在同名商品之间可能混淆，因此
要求候选显著领先次优，否则放弃而不是塞错图。

## 安装

设置 → 插件，上传对应 zip。安装后需要：

1. 把插件 ID 加进对应的类型路由（影片刮削 → 类型路由）：
   - `monocon.shirouto_actor` → 有码 / 素人
   - `monocon.uncensored_gallery` → 无码
   - `monocon.amazon_poster` → 有码（放在 `dmm` 之后，作为海报的回退来源）
2. 加进字段优先级（影片刮削 → 字段优先级）：
   - `actors`：`monocon.shirouto_actor`
   - `extrafanart`：`monocon.uncensored_gallery`
   - `poster`：`monocon.amazon_poster`

插件 ID 是持久化 key，出现在路由、raw、source_urls 与缓存中，**发布后不会再改名**。

## 依赖

`monocon.shirouto_actor` 与 `monocon.uncensored_gallery` 只依赖主机提供的 `amane.plugin` 与标准库。

`monocon.amazon_poster` 额外用到主机的 `zxing-cpp`（读条码）与 `Pillow`（缩略图与直方图），
这两个包主程序已经自带，无需单独安装。
