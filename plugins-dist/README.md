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

## 安装

设置 → 插件，上传对应 zip。安装后需要：

1. 把插件 ID 加进对应的类型路由（影片刮削 → 类型路由）：
   - `monocon.shirouto_actor` → 有码 / 素人
   - `monocon.uncensored_gallery` → 无码
2. 加进字段优先级（影片刮削 → 字段优先级）：
   - `actors`：`monocon.shirouto_actor`
   - `extrafanart`：`monocon.uncensored_gallery`

插件 ID 是持久化 key，出现在路由、raw、source_urls 与缓存中，**发布后不会再改名**。

## 依赖

只依赖主机提供的 `amane.plugin` 与标准库，无需额外安装 pip 包。
