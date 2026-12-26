# <img src="web/src/assets/incake-mark.svg" width="38" alt=""> incake

**把存款、证券和加密资产记在同一本账里。**

incake 是一款在 Mac 上本地运行的开源个人财务软件。按原币核对不同账户，用一种货币看清净资产。每个月，你都可以分开查看日常收支、投资盈亏和汇率变动的影响。

**Mac 版**　[DMG](https://github.com/leslieeeth/incake/releases/download/v0.1.0-beta.4.3/incake-0.1.0-beta.4.3-macos-arm64.dmg)　[ZIP](https://github.com/leslieeeth/incake/releases/download/v0.1.0-beta.4.3/incake-0.1.0-beta.4.3-macos-arm64.zip)　[incake 官网与演示](https://incake.app/)　[安装指南](docs/install.md)　[快速上手](#快速上手)　[支持的账单](#imports)　[English](docs/README.en.md)

![演示账本的七月总览，显示账面净资产、每日估值和实际收付](docs/screenshots/overview-zh.png)

## 为什么净资产的变化和收付净额不同？

演示账本里，7 月的日常收付净额是 **4,664.25 元**。打开“报表”看同一个月，工资、投资估值变动和汇兑收益合计 19,194.42 元，扣除 7,612.73 元费用，正好是总览里的 **11,581.69 元**。

例如，把 3,800 元转进自己的证券账户，银行余额会减少，净资产不变。一次付清 1,200 元的年费，选择按 12 个月分摊，当月现金支出是 1,200 元，当月费用是 100 元。incake 用复式记账和权责发生制把这两件事分开记录。

<details>
<summary>查看投资持仓和收益率</summary>

![演示账本中的 BTC 和 QQQM 持仓，按原币保留成本，按人民币汇总市值](docs/screenshots/investments-zh.png)

</details>

## 快速上手

想先看看效果？在“创建账本”页点**试用演示账本**，选择 **2026 年 7 月**，对照上图查看总览和报表。

创建自己的账本时，选择人民币、港币、美元或欧元作为记账本位币。确认建账后，本位币固定。各账户按原币核对余额，报表用本位币汇总。账户可以在建账后添加。

1. **导入首份账单**　在**账户 → 添加账户**搜索银行，选择对应的地区和账户类型。点**选择首份账单**或直接拖入文件。核对账户名称、月份、币种和收支方向，点**添加账户并导入**。
2. **核对并入账**　在**月结 → 核对与入账**检查转账、退款和重复记录，核对余额后入账。完成**月末结账**后，可在**报表**查看资产负债表、利润表、现金流量表、所有者权益变动表及附注，追溯凭证或导出 Excel。
3. **导入下个月的账单**　在**月结 → 账单与取数**选好月份，把文件拖到对应账户行，或点**选择文件**。incake 会按这个账户的格式读取。

[账单与币种说明](docs/statements.md)　[使用指南](https://guide.incake.app/)

<a id="imports"></a>

## 哪些账单可以导入？

| 账户或来源 | 文件或连接方式 |
| --- | --- |
| 汇丰新加坡、Chase、德国 N26 等 | [查询 177 种社区 CSV 格式](https://github.com/leslieeeth/incake-connectors#directory)，可在添加账户时离线读取 |
| 中国银行 | 手机银行申请的借记卡交易流水 PDF |
| 汇丰香港 | HSBC One 月结单 PDF |
| 众安银行（ZA Bank） | 银行账户用综合月结单 PDF，投资账户用投资月结单 PDF |
| N26 | 主账户的意大利语欧元月结单 PDF |
| 支付宝、微信支付、AlipayHK | 支付宝交易记录 CSV、微信支付账单 XLSX、AlipayHK 交易记录证明 PDF |
| Wise | 英文期间结单 CSV 或原始多币种 ZIP，保留原文件名。也可连接账户同步。交易明细 CSV 用于补充出资信息 |
| 盈透证券（IBKR）、Kraken | 通过 IBKR Flex 或 Kraken 连接获取交易及持仓 |

**选文件前**　同一家银行有多种 CSV 格式时，点**查看示例**比对列顺序。首次添加银行账户时，加密的 PDF 需先在本机解密。

**核对币种**　账单含多个结算币种时，incake 会分币种列出金额。文件缺少币种时，按提示选择账户币种。

**没有匹配的格式？** 在银行列表点**添加其他银行或机构**。建好账户后，从**收支 → 批量补记 → 下载标准表**获取模板，填写日期、摘要、金额。每份限一个账户、一个币种、一个月份，最多 100 笔。[申请新格式](https://github.com/leslieeeth/incake-connectors/issues/new?template=format.yml)

## 用 AI 查询账本

[下载配套 MCP 包](https://github.com/leslieeeth/incake/releases/download/v0.1.0-beta.4.3/incake-0.1.0-beta.4.3-mcp-macos-arm64.zip)　[安装与权限](docs/interfaces/local-mcp.md)

本地 MCP 默认只读主账本。切换桌面账本时，AI 查询的仍是主账本。使用云端模型时，查询结果可能发送给模型服务商。

账本和账单保存在本机。连接在线账户和检查格式更新会访问相应服务。[数据与隐私](SECURITY.md)

[贡献账单格式](https://github.com/leslieeeth/incake-connectors#contribute)　[反馈问题](https://github.com/leslieeeth/incake/issues)　[从源码构建](docs/build.md)

[AGPL-3.0-only](LICENSE)　[适配器 MIT 许可](incake_connectors/LICENSE)　[第三方声明](THIRD_PARTY_NOTICES.txt)　[品牌使用](BRANDING.md)
