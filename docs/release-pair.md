# incake Mac 与 MCP 联合发行规则

每次发布同一版本的主应用、源码、可选 MCP 包与校验清单。默认在本地 Apple Silicon 虚拟机验收，使用全新的合成账本和测试账户。GitHub 负责分发。托管工作流只可按需手动触发，不要求把每次本地验收送上 GitHub。

## 版本与权限

- 同一安装路径只保留一个用户入口。客户端只登记一次 ledger-mcp。已开通的连接从所选应用的 Contents/Resources 加载运行时、MCP 模块、财务引擎和安装绑定。接口包不得携带旧版 server、财务引擎或账本。未启用的客户端保持未启用，保留既有权限。主账本和当前窗口选择的账本分开管理。
- 应用版本与当次发布的 MCP 包版本相同。SDK、协议、数据格式、连接器目录分别按兼容约束验证。MCP 的 serverInfo.version 是协议服务实现版本，不能拿它判断桌面版本。用安装后的 ledger-mcp --check 核对实际加载来源。
- 新构建在签名前生成 mcp-compatibility.json。首次从旧版升级时，验证原入口由桌面自动迁移。以后原位更换应用，验证桌面启动及客户端独立重连均可加载同版内置包。检查应用、启动器和安装绑定三者版本一致。即使 SDK 和 ABI 相容，版本不符也要停止启动。安装目标变动或账本身份不符时拒绝继续操作。回退须匹配应用、SDK、数据格式及备份。

## 每次发版必须执行

1. 冻结公开源码提交和文件清单。核对下载说明、版本、主程序和包内解释器、应用标识、数据目录、钥匙串服务、财务模块、MCP 脚本、CSV 服务与 Wasm 摘要、前端资产及通知清单。新代码不得只加到开发目录。禁止带入用户目录、密钥、账单、个人图标包、内部服务名及开发运行时。
2. 用已审计的 SDK 目录生成配套包。SDK 目录摘要固定在 tools/check_desktop_release.py。若依赖改变，逐项核实来源、wheel、原生架构、许可证及隐私，再更新摘要和兼容声明。始终保留旧安装包。不得只改版本号或把旧 ZIP 改名。
3. 在全新临时目录解包两份实际下载件。验证签名、版本、MCP 文件清单、SDK 与安装器摘要。两次安装后须能以同一入口运行。另测设置启用、权限变更、立即停用、已停用状态跨版本保留、内置包损坏与修复。三档 stdio 工具集合、合成报表及收支查询、旧连接拒绝和回退均须通过。检查收支方向、精度、原币和本位币、缺数与多账本隔离。工具增减或权限变化必须审阅预期集合。
4. 同一 Mac ZIP 通过历史版本逐个直升、逐版升级、重启、非主账本恢复和回退。独立虚拟机验证登录钥匙串合成凭据与原生窗口，不能使用真实资料。检查 CSV 隔离、限制、旧格式关联、两种仅预览格式、重复上传、入账及归档重放。保持原有设备设置、图标、目录签名和人工决定。目录过期、凭据不可用和升级中断要有明确的恢复入口。
5. 版本、源码、验收环境和两个 ZIP 的 SHA-256 写入同一回执。无窗口检查只产生 partial.json。离线虚拟机另存原生结果和对应 ZIP 摘要，不将未运行的项目标为通过。任一必要检查失败、缺包、跳过、混版或摘要改变，停止发布。更换产物后重新验证。
6. 发布后从公开链接回下载，核对资产状态、字节数、SHA-256、版本标签和安装指引。已发布版本不得静默替换同名文件。Beta 4.2 已发布的三个原始附件保持不变，另附 MCP 包和 MCP-SHA256SUMS。后续新版本在 SHA256SUMS 内统一列出所有 ZIP 和 DMG。

## DMG 交付

原生 `check` 验收通过后，从候选 ZIP 解出的同一份 `incake.app` 生成同目录的 `incake-$VERSION-macos-arm64.dmg`。不要重建或重新签名。只读挂载后核对应用签名、文件内容、文件权限、符号链接目标和指向 `/Applications` 的链接，卸载成功后将文件名和 SHA-256 写入 `verified.json` 的 `dmg` 字段。`headless` 不生成 DMG。MCP ZIP 在签名前放入应用的 `Contents/Resources`。首次打包时，从已签名应用中将该 ZIP 原样复制到全新的交付目录，作为独立下载件。验收时两者的 SHA-256 必须一致。

## 本地复验

使用 Python 3.12，先运行 `python3 --version` 确认当前解释器版本。在已核实的源码树中运行。VERSION 为不含 v 的完整应用版本，ARTIFACTS 为已包含 Mac ZIP 和独立 MCP ZIP 的交付目录，WORK 为准备历史版本的独立目录。复验时保留两份原始交付件，不要从应用中重新提取或覆盖独立包。

~~~sh
python3 -IB tools/check_desktop_release.py "$VERSION" "$ARTIFACTS/incake-$VERSION-macos-arm64.zip"
python3 -ISB tools/macos_release_gate.py prepare "$VERSION" "$WORK"
python3 -ISB tools/macos_release_gate.py headless "$VERSION" "$WORK" --package "$ARTIFACTS/incake-$VERSION-macos-arm64.zip"
~~~

仅在专用测试机上用 check 模式替代 headless 完成原生验收，或在离线虚拟机独立复验并保存同一 ZIP 摘要和原生结果。历史版本查询要求候选尚未发布，已发行版本可单独运行 check_desktop_release.py 核对配套包。安装和客户端连接见[本地 MCP](interfaces/local-mcp.md)。

## 交付清单

原生验收完成后，在全新的交付目录中放入应用 ZIP、DMG、MCP ZIP、源码 ZIP、`SOURCE_COMMIT` 和 `verified.json`。源码 ZIP 和 `SOURCE_COMMIT` 必须来自构建时冻结的同一提交。若需生成这两份文件，使用完整提交号 `COMMIT`。

~~~sh
git archive --format=zip --prefix="incake-$VERSION/" "$COMMIT" -o "$ARTIFACTS/incake-$VERSION-source.zip"
printf '%s\n' "$COMMIT" > "$ARTIFACTS/SOURCE_COMMIT"
~~~

执行以下命令核对版本、应用及 MCP 交付件的摘要，并检查 ZIP 注释中的提交号与 `SOURCE_COMMIT` 中的 40 位小写十六进制提交号一致。缺件、多余文件、目录或符号链接都会使校验失败。提交号比对用于发现混版，源码内容仍须按发行规则独立核验。

~~~sh
python3 -ISB tools/macos_release_gate.py checksums "$VERSION" "$ARTIFACTS"
(cd "$ARTIFACTS" && shasum -a 256 -c SHA256SUMS)
~~~
