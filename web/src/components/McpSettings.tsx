import { useCallback, useEffect, useRef, useState } from 'react'
import { common, useI18n } from '../i18n'
import type { McpAccess, McpAction, McpState } from '../lib/desktop'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from './ui/dialog'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from './ui/select'
import { Tabs, TabsContent, TabsList, TabsTrigger } from './ui/tabs'

export function useMcpSupport(available: boolean) {
  const [supported, setSupported] = useState(false)
  useEffect(() => {
    if (!available) return
    let active = true
    async function probe() {
      try {
        const state = await window.pywebview?.api?.mcp_settings?.('status')
        if (active) setSupported(!!state)
      } catch {
        // A failed status request can be retried from the dialog.
        if (active) setSupported(true)
      }
    }
    void probe()
    window.addEventListener('pywebviewready', probe)
    return () => { active = false; window.removeEventListener('pywebviewready', probe) }
  }, [available])
  return available && supported
}

export function McpSettings({ onClose }: { onClose: () => void }) {
  const { t } = useI18n()
  const [state, setState] = useState<McpState | null>(null)
  const [pending, setPending] = useState<McpAction | null>(null)
  const [notice, setNotice] = useState<McpAction | null>(null)
  const [wasClientManaged, setWasClientManaged] = useState(false)
  const [failed, setFailed] = useState(false)
  const running = useRef(false)
  const enableButton = useRef<HTMLButtonElement>(null)
  const accessTrigger = useRef<HTMLButtonElement>(null)
  const run = useCallback(async (action: McpAction, access?: McpAccess) => {
    if (running.current) return
    running.current = true
    setPending(action)
    setNotice(null)
    try {
      const bridge = window.pywebview?.api?.mcp_settings
      if (!bridge) throw new Error()
      const next = access ? await bridge(action, access) : await bridge(action)
      if (!next) throw new Error()
      if (next.access === 'client') setWasClientManaged(true)
      setState(next)
      setFailed(false)
      if (!next.error) setNotice(action)
    } catch {
      setFailed(true)
    } finally {
      running.current = false
      setPending(null)
    }
  }, [])
  useEffect(() => { void run('status') }, [run])
  useEffect(() => {
    if (notice === 'enable' || notice === 'repair') accessTrigger.current?.focus()
    if (notice === 'disable') enableButton.current?.focus()
  }, [notice])

  const problem = failed ? 'failed' : state?.error
  const errors = {
    setup: t('请先完成主账本设置。', 'Finish setting up your main ledger first.'),
    binding: t('请将 incake 放回启用 MCP 时的位置。', 'Return incake to its original location.'),
    install: t('MCP 安装不完整。', 'The MCP installation is incomplete.'),
    check: t('本机 MCP 未通过安装检查。', 'The local MCP installation did not pass the check.'),
    failed: t('无法确认 MCP 状态。', 'Could not confirm MCP status.'),
    stale: t('MCP 设置已变更。', 'MCP settings have changed.'),
  }
  const accessLabel = t('主账本权限', 'Main ledger access')
  const levels = {
    read: t('只读', 'Read only'),
    daily: t('日常记账', 'Daily entries'),
    monthly: t('日常记账与月度草稿', 'Daily entries and monthly drafts'),
    client: t('跟随客户端', 'Set by client'),
  }
  const busy = pending !== null
  const retryEnable = problem === 'install' && !state?.enabled
  const repair = problem === 'install' || problem === 'check'
  return <Dialog open onOpenChange={open => { if (!open) onClose() }}>
    <DialogContent scrollable className="grid-cols-1 sm:max-w-md">
      <DialogHeader><DialogTitle>{t('AI 连接（MCP）', 'AI connection (MCP)')}</DialogTitle></DialogHeader>
      {!state && !problem && <p role="status">{t(...common.loading)}</p>}
      {problem && <p role="alert" className="m-0 text-neg">{errors[problem]}</p>}
      {state && !problem && !state.enabled && <>
        <p className="m-0">{t('允许 AI 客户端只读访问主账本。', 'Give AI clients read-only access to your main ledger.')}</p>
        <Button ref={enableButton} className="justify-self-start" disabled={busy} loading={pending === 'enable'}
          onClick={() => void run('enable')}>{t('启用 MCP', 'Enable MCP')}</Button>
      </>}
      {state?.enabled && !problem && <>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>{accessLabel}</span>
          <Select value={state.access} disabled={busy} size="compact" wrapLabels
            onValueChange={value => { if (value && value !== 'client' && value !== state.access) void run('access', value) }}>
            <SelectTrigger ref={accessTrigger} className="max-w-full" aria-label={accessLabel}><SelectValue>{levels[state.access]}</SelectValue></SelectTrigger>
            <SelectContent align="end" className="w-max max-w-(--available-width)">
              {state.access === 'client' && <SelectItem value="client" disabled>{levels.client}</SelectItem>}
              <SelectItem value="read">{levels.read}</SelectItem>
              <SelectItem value="daily">{levels.daily}</SelectItem>
              <SelectItem value="monthly">{levels.monthly}</SelectItem>
            </SelectContent>
          </Select>
        </div>
        {notice === 'access' && <p className="m-0 text-ink-2" role="status">
          {wasClientManaged
            ? t('要让客户端跟随此设置，请用下方配置重新连接。', 'Reconnect with the configuration below to follow this setting.')
            : t('重新连接客户端以应用新权限。', 'Reconnect your client to apply the new permissions.')}
        </p>}
        {state.command && <ClientConfig command={state.command}/>}
        {notice === 'check' && <p className="m-0 text-pos" role="status">
          {t('本机 MCP 安装正常。', 'MCP is installed correctly.')}
        </p>}
      </>}
      {(problem || state?.enabled) && <div className="flex flex-wrap items-center justify-between gap-2">
        {problem && <Button size="sm" variant="secondary" disabled={busy} loading={busy && pending !== 'disable'}
          onClick={() => void run(retryEnable ? 'enable' : repair ? 'repair' : 'status')}>
          {retryEnable ? t('重试启用', 'Retry enabling') : repair ? t('修复安装', 'Repair installation') : t(...common.refresh)}
        </Button>}
        {!problem && <Button size="sm" variant="outline" disabled={busy} loading={pending === 'check'}
          onClick={() => void run('check')}>{t('检查安装', 'Check installation')}</Button>}
        {state?.enabled && <Button size="sm" variant="danger" disabled={busy} loading={pending === 'disable'}
          onClick={() => void run('disable')}>{t('停用 MCP', 'Disable MCP')}</Button>}
      </div>}
    </DialogContent>
  </Dialog>
}

function ClientConfig({ command }: { command: string }) {
  const { t } = useI18n()
  const server = { command, args: ['--access', 'configured'] }
  const codex = "codex mcp add ledger-local -- '" + command.replaceAll("'", "'\\''") + "' --access configured"
  const claude = JSON.stringify({ mcpServers: { 'ledger-local': server } }, null, 2)
  return <Tabs defaultValue="codex">
    <TabsList aria-label={t('连接客户端', 'Connect a client')}>
      <TabsTrigger value="codex" className="px-2">Codex</TabsTrigger>
      <TabsTrigger value="claude" className="px-2">Claude Desktop</TabsTrigger>
      <TabsTrigger value="other" className="px-2">{t('其他', 'Other')}</TabsTrigger>
    </TabsList>
    <TabsContent value="codex">
      <CopyConfig text={codex} label={t('复制命令', 'Copy command')}
        hint={t('在终端运行命令，然后重启 Codex。', 'Run this command in Terminal, then restart Codex.')}/>
    </TabsContent>
    <TabsContent value="claude">
      <CopyConfig text={claude} label={t('复制配置', 'Copy configuration')}
        hint={t('将 ledger-local 加入 Claude Desktop 配置，然后重启客户端。', 'Add ledger-local to your Claude Desktop configuration, then restart Claude.')}/>
    </TabsContent>
    <TabsContent value="other">
      <CopyConfig text={JSON.stringify(server, null, 2)} label={t('复制配置', 'Copy configuration')}
        hint={t('在客户端添加 stdio 服务，填入命令和参数。', 'Add a stdio server in your client using this command and arguments.')}/>
    </TabsContent>
  </Tabs>
}

function CopyConfig({ text, label, hint }: { text: string; label: string; hint: string }) {
  const { t } = useI18n()
  const [copied, setCopied] = useState<boolean | null>(null)
  async function copy() {
    try {
      await navigator.clipboard.writeText(text)
      setCopied(true)
    } catch { setCopied(false) }
  }
  return <div className="grid min-w-0 gap-2">
    <p className="m-0 text-ink-2">{hint}</p>
    <pre className="m-0 min-w-0 rounded-input bg-bg-neutral p-3 text-min whitespace-pre-wrap select-text [overflow-wrap:anywhere]">{text}</pre>
    <div className="flex flex-wrap items-center gap-2">
      <Button size="compact" onClick={() => void copy()}>{label}</Button>
      {copied !== null && <span role="status" className="text-min text-ink-2">{copied
        ? t('已复制', 'Copied')
        : t('复制失败，请手动选择上方文字。', 'Could not copy. Select the text above.')}</span>}
    </div>
  </div>
}
