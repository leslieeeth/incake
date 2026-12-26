# incake MCP for Apple Silicon

[English](#english)

## 安装

仅安装桌面应用不会启用 MCP。安装器只支持正式版应用。

1. 从 [incake 发行页](https://github.com/leslieeeth/incake/releases) 获取同一版本的 Mac 应用和 `SHA256SUMS`。在安装或打开应用前，用 `shasum -a 256` 核对下载的 DMG 或应用 ZIP 与清单中的对应摘要。校验通过后将应用安装到 `/Applications/incake.app`。
2. 在访达中右键点按 `incake.app`，选择“显示包内容”，打开 `Contents/Resources`。将 `incake-版本号-mcp-macos-arm64.zip` **复制**到“下载”目录下的新文件夹。请勿移动原文件或在应用内解压，否则应用签名校验会失败。如果没有内置包，从同一发行页下载配套 MCP ZIP。
3. 无论使用哪种方式，解压前都要用 `shasum -a 256` 核对该 MCP ZIP 与发行页中同名文件的 SHA-256。内置包与独立包应完全一致。任一摘要缺失或不匹配时请停止安装。
4. 打开应用完成建账或使用已有主账本，再退出应用。在“下载”目录下解压已核实的 MCP ZIP，用终端进入解压得到的 `LedgerMCP` 文件夹，运行下方命令。

安装器会检查应用签名、版本及 SDK。只安装到当前用户目录，不会写账、读取应用密码或修改 AI 客户端配置。

~~~sh
/bin/sh install.sh "/Applications/incake.app"
"$HOME/Library/Application Support/LedgerMCP/ledger-mcp" --check
~~~

如使用 Codex，可按需登记一次只读连接。其他客户端使用同一个 stdio 命令的绝对路径。不要把尖括号、引号或文件名后的参数写进可执行文件路径。

~~~sh
codex mcp add ledger-local -- "$HOME/Library/Application Support/LedgerMCP/ledger-mcp" --access read
~~~

默认 read 为只读。daily 可准备日常记账和备注操作，monthly 还可处理月度草稿与预览。写入仍须核对目标并按提示确认。MCP 只绑定主账本，不跟随桌面切换到其他账本。使用远程模型时，工具结果可能离开本机。不要向模型提供应用密码或密钥。

**升级与回退**　断开客户端并退出应用，备份数据，原位替换应用。即使 SDK 版本没变，也要从同版本的 MCP 包重新运行上面的安装和检查命令。确认 `version` 和 `launcher` 都是目标版本后再重连。不要复制旧 server 文件。回退时同时恢复匹配的应用、MCP 和数据备份。停止使用可在客户端移除连接，例如运行 codex mcp remove ledger-local。

## English

Installing the desktop app alone does not enable MCP. The installer requires a release app.

1. Download the Mac app and `SHA256SUMS` from the same [release](https://github.com/leslieeeth/incake/releases). Before installing or opening incake, use `shasum -a 256` to compare the DMG or app ZIP with its published checksum. Install the verified app in Applications.
2. In Finder, right-click `incake.app`, choose **Show Package Contents**, and open `Contents/Resources`. **Copy** `incake-<version>-mcp-macos-arm64.zip` to a new folder in Downloads. Moving the original ZIP or extracting it inside the app breaks signature verification. If the ZIP is absent, download the matching MCP package from the same release.
3. For either source, run `shasum -a 256` on the MCP ZIP before extraction. Compare it with the published SHA-256 for the standalone ZIP of that name. The two copies must be identical. Stop if either checksum is missing or does not match.
4. Open incake once to set up the main ledger, then quit. Extract the verified ZIP in Downloads and run the two installation commands above from the extracted `LedgerMCP` folder. Use the actual path of your app. The installer is offline and uses the embedded Python runtime.

Register the stdio command shown above in your client only if you want to enable access. The default, read, is read-only. The daily and monthly modes add operations and require separate authorization. Review entries before confirming. The connection stays on the registered main ledger even when the desktop changes ledgers. A remote model may receive tool results. Do not share credentials.

Before updating, disconnect clients, quit the app and back up your data. Replace the app at the same path. Run the install and check commands above from the matching MCP package even if the SDK version is unchanged. Reconnect only after both `version` and `launcher` show the expected version. Never copy an old server into the app. To roll back, restore the matching app, companion and data backup. Remove the server from the client to revoke access.

The companion contains the installer source and Python SDK dependencies. See LICENSE, sdk/SDK-NOTICES.txt and sdk/NATIVE-NOTICES.txt for licensing and corresponding sources. The app’s source is distributed with the same release. The macOS build is ad hoc signed and has not been notarized by Apple.
