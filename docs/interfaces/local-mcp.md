# incake MCP for Apple Silicon

[English](#english)

## 从设置启用

1. 安装并打开[正式版 incake](../install.md)，完成主账本设置。
2. 在「设置 → AI 连接（MCP）」点「启用 MCP」。默认只读主账本，切换桌面账本不会改变 AI 的访问对象。
3. 选择客户端，按提示复制命令或配置。首次登记后重新连接客户端。客户端会按需启动服务，平时可以关闭 incake。

「检查安装」验证本机启动器、SDK 和应用版本。客户端配置保存在客户端，incake 不替你修改。使用云端模型时，查询结果可能发送给模型服务商。

### 权限

- **只读**允许查账和查看报表。
- **日常记账**增加记账和备注工具。
- **日常记账与月度草稿**还可准备月度分类、更正草稿和预览。写入仍须按提示确认。

更改权限后重新连接。「停用 MCP」会阻止新连接和已有连接的后续账本请求。重新启用时从只读开始。

设置页生成的配置使用 `--access configured`，权限跟随 incake。旧版手动安装迁移后显示「跟随客户端」，保留各客户端原有的 `read`、`daily` 或 `monthly` 设置，未指定时只读。改用应用权限后，原有显式参数仍限制该客户端的最高权限。需要跟随应用时，改用设置页中的配置。

### 更新与回退

先断开客户端，退出应用并备份账本。将新版放回原位置并打开，已启用的 MCP 会自动从内置包更新，再重连客户端即可。首次从旧版升级时请先打开 incake，以迁移旧入口。此后客户端也可在下次启动时完成同步。停用状态会保留。安装失败时在「AI 连接（MCP）」中检查或修复安装。

回退时使用匹配的数据备份。支持设置入口的版本会重新匹配自己的 MCP。回退到没有此入口的旧版时，按该版本的说明重新安装配套包。

## 手动安装与旧版

Beta 4.3 等没有设置入口的版本，仍须在每次升级后从[同一发行页](https://github.com/leslieeeth/incake/releases)获取同版 MCP ZIP。用 `shasum -a 256` 对照发行清单核对应用及 MCP 包后再解压。若从应用的 Contents/Resources 获取 ZIP，先复制到应用外的新目录，保留原件。进入解压后的 LedgerMCP 目录运行以下命令。

~~~sh
/bin/sh install.sh "/Applications/incake.app"
"$HOME/Library/Application Support/LedgerMCP/ledger-mcp" --check
~~~

在 Codex 中登记只读连接的命令如下。其他客户端使用相同的绝对路径和参数。

~~~sh
codex mcp add ledger-local -- "$HOME/Library/Application Support/LedgerMCP/ledger-mcp" --access read
~~~

## English

Open the [release app](../install.md) and set up the main ledger. Go to **Settings → AI connection (MCP) → Enable MCP**. Choose your client and copy its command or configuration. Register it once and reconnect. The client starts MCP on demand, even when incake is closed. **Check installation** verifies the local launcher, SDK and app. Configure the client separately.

Access starts as read-only and always targets the main ledger. Daily entries adds entry and note tools. The monthly option also allows classification drafts and previews. Confirm writes when prompted. A remote model may receive query results.

New configurations use `--access configured` to follow the app. Migrated manual installations retain their client settings. Explicit `read`, `daily` and `monthly` arguments still cap each client's access after you choose a level in incake. Reconnect after changes. Disabling MCP blocks further ledger requests on existing and new connections. Enabling it again starts with read-only access.

Before an update, disconnect clients, quit incake and back up the ledger. Replace the app in place and open it once to migrate an older installation. Enabled connections use the matching bundled package automatically. Future client launches can also complete the update. Disabled connections stay off. For rollback, restore compatible data and use the matching app.

For releases without the settings menu, including Beta 4.3, install the matching MCP ZIP after each upgrade or rollback. Verify the app and ZIP against the checksums on the same [release page](https://github.com/leslieeeth/incake/releases). If using an embedded ZIP, copy it outside the app before extraction. Run the two installation commands above from the extracted LedgerMCP folder, then register the read-only command in your client.
