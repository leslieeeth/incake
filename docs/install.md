# 在 Mac 上安装 incake

[English](#english)　[返回首页](../README.md)

仅支持 Apple 芯片 Mac。在苹果菜单的「关于本机」查看芯片型号。

1. 在[发布页](https://github.com/leslieeeth/incake/releases/tag/v0.1.0-beta.4.3)下载 `incake-0.1.0-beta.4.3-macos-arm64.zip` 和 `SHA256SUMS`。
2. 在下载目录运行下方命令，将结果与清单中的同名文件核对。摘要不一致时请勿打开。
3. 解压，将 `incake.app` 移到系统「应用程序」文件夹（`/Applications/incake.app`）。升级前先退出应用、备份账本并保留旧版 ZIP，在原位置替换应用。请将账本存放在应用包之外。

~~~sh
shasum -a 256 incake-0.1.0-beta.4.3-macos-arm64.zip
~~~

也可以下载同一发布页的 `incake-0.1.0-beta.4.3-macos-arm64.dmg`。用 `shasum -a 256` 核对映像与校验清单中的同名记录。打开映像，将 `incake.app` 拖入「应用程序」，然后推出映像。

本版只有本地临时签名，没有 Developer ID 签名，未经 Apple 公证。若 macOS 无法验证开发者，请先确认来源并参阅 [Apple 的说明](https://support.apple.com/zh-cn/102445)。若提示文件有害或损坏，请停止安装。

账本目录为 `~/Library/Application Support/incake`。首次运行不会自动迁移其他版本的账本。升级前退出应用，备份整个目录。回退时保留新版数据，使用旧版程序和与之配套的备份。

若「设置」里有「AI 连接（MCP）」，打开新版后会自动更新已启用的 MCP。Beta 4.3 等旧版按[手动安装说明](interfaces/local-mcp.md#手动安装与旧版)操作。

## English

1. On an Apple Silicon Mac, download `incake-0.1.0-beta.4.3-macos-arm64.zip` and `SHA256SUMS` from the [release page](https://github.com/leslieeeth/incake/releases/tag/v0.1.0-beta.4.3).
2. Run the command above in the download folder. Check the digest against the entry for the Mac ZIP. Stop if they differ.
3. Unzip and move the app to `/Applications/incake.app`. Before upgrading, quit incake, back up your books and keep the previous ZIP. Replace the app in place. Keep your books outside the app bundle.

You can also download `incake-0.1.0-beta.4.3-macos-arm64.dmg` from the same release. Run `shasum -a 256` on the image and compare the result with the matching entry in `SHA256SUMS`. Open the image, drag `incake.app` to Applications and eject the image.

This build has an ad hoc signature only. It has no Developer ID signature or Apple notarization. If macOS cannot verify the developer, confirm the source and read [Apple’s guidance](https://support.apple.com/en-us/102445). Stop if macOS reports damage or malware.

Books are stored in `~/Library/Application Support/incake`. Other versions’ books are not migrated automatically. Quit before backing up the entire folder. To roll back, keep the newer data separate and restore the previous app with its matching backup.

If Settings includes AI connection (MCP), opening the updated app syncs enabled installations. For older versions such as Beta 4.3, follow the [manual instructions](interfaces/local-mcp.md#english).
