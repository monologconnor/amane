# 来源插件

补充性质的单一元数据来源，从主程序移出，按插件形式安装。

## 插件

| 插件 ID | 提供 | 适用类型 | 说明 |
|---|---|---|---|
| `monocon.avwiki` | 演员名 | 有码 / 素人 | av-wiki.net：按番号揭晓出演者艺名 |
| `monocon.shiroutoname` | 演员名 | 素人 | shiroutoname.com：素人厂牌的出演者名（与 av-wiki 互补） |
| `monocon.showchannel` | 剧照 | 无码 | show-channel.net：カリビアンコム 整组剧照 |
| `monocon.guidechannel` | 剧照 | 无码 | guide-channel.net：HEYZO 整组剧照 |
| `monocon.onepondochannel` | 剧照 | 无码 | show-channel.com：一本道 整组剧照 |

av-wiki 与 shiroutoname 都会补上被隐藏的演员名；两个 channel 站给的是厂商官网只公开少量样本之外的整组剧照。

## 安装

设置 → 插件，上传对应 zip。安装后需要：

1. 把插件 ID 加进对应的类型路由（影片刮削 → 类型路由）
2. 需要时加进字段优先级（影片刮削 → 字段优先级）：
   - `actors`：`monocon.avwiki`、`monocon.shiroutoname`
   - `extrafanart`：三个 channel 插件

插件 ID 是持久化 key，出现在路由、raw、source_urls 与缓存中，**发布后不会再改名**。

## 依赖

只依赖主机提供的 `amane.plugin` 与标准库，无需额外安装 pip 包。
