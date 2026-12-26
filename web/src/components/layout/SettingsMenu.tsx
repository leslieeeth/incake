import { useEffect, useRef, useState } from 'react'
import type { UpdateAction, UpdateState } from '../../lib/desktop'
import { IconPreferences, useDeviceIcons } from '../ChannelIcon'
import { Check, Settings } from 'lucide-react'
import { useRead } from '../../api/useRead'
import { workspaceApi } from '../../api/workspaces'
import { useWorkspaceSwitch } from '../../hooks/setup/useWorkspaceSwitch'
import { common, useI18n } from '../../i18n'
import { hoverCloseDelay, hoverOpenDelay } from '../../lib/motion'
import { WorkspaceSettings } from '../WorkspaceSettings'
import { McpSettings, useMcpSupport } from '../McpSettings'
import { Button } from '../ui/button'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '../ui/dialog'
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuGroup, DropdownMenuItem,
  DropdownMenuLabel, DropdownMenuTrigger,
} from '../ui/dropdown-menu'

export function SettingsMenu({ appearanceOnly = false }: { appearanceOnly?: boolean }) {
  const canUseIcons = useDeviceIcons()
  const [iconsOpen, setIconsOpen] = useState(false)
  const [asked, setAsked] = useState(false)
  const [manage, setManage] = useState(false)
  const [mcpOpen, setMcpOpen] = useState(false)
  const [about, setAbout] = useState(false)
  const [updates, setUpdates] = useState<UpdateState | null>(null)
  const [checking, setChecking] = useState(false)
  const [notice, setNotice] = useState<'failed' | 'current' | null>(null)
  useEffect(() => {
    let active = true
    const connect = async () => {
      const bridge = window.pywebview?.api?.app_updates
      if (!bridge) return
      try {
        const info = await bridge('status')
        if (!active || !info) return
        setUpdates(info)
        if (!info.automatic) return
        const result = await bridge('auto')
        if (active && result && !result.failed) setUpdates(result)
      } catch {   }
    }
    void connect()
    const timer = window.setInterval(connect, 24 * 60 * 60 * 1000)
    window.addEventListener('pywebviewready', connect)
    return () => { active = false; window.clearInterval(timer); window.removeEventListener('pywebviewready', connect) }
  }, [])
  async function update(action: UpdateAction) {
    setChecking(true)
    setNotice(null)
    try {
      const result = await window.pywebview?.api?.app_updates?.(action)
      if (!result || result.failed) setNotice('failed')
      else {
        setUpdates(result)
        if (action === 'check' && !result.latest) setNotice('current')
      }
    } catch { setNotice('failed') } finally { setChecking(false) }
  }
  const preferencePicked = useRef(false)
  const { locale, theme, setLocale, setTheme, saveFailed, saveRetrying, retrySave, t } = useI18n()
  const listing = useRead(asked && !appearanceOnly ? '/api/workspaces' : null, workspaceApi.workspaces)
  const canUseMcp = useMcpSupport(!appearanceOnly && !!listing.data && !listing.data.public_demo)
  const permission = useRead(asked && !appearanceOnly && listing.data && !listing.data.public_demo ? '/api/ledgers' : null, workspaceApi.ledgers)
  const { pending, failure, switchTo } = useWorkspaceSwitch(listing.data)
  const items = listing.data?.workspaces.filter(workspace => workspace.exists) ?? []

  return <>
    <DropdownMenu size="compact" onOpenChange={(open, change) => {
      if (!open && preferencePicked.current && change.reason === 'trigger-hover') { change.cancel(); return }
      if (open) setAsked(true)
      else preferencePicked.current = false
    }}>
      <DropdownMenuTrigger openOnHover delay={hoverOpenDelay()} closeDelay={hoverCloseDelay()}
        render={<Button type="button" size="icon-sm" variant="ghost" aria-label={t(...common.settings)} title={t(...common.settings)} />}>
        <Settings aria-hidden="true"/>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-72 max-w-(--available-width)">
        <DropdownMenuGroup aria-label={t('语言', 'Language')}>
          <DropdownMenuLabel>{t('语言', 'Language')}</DropdownMenuLabel>
          <PreferenceItem checked={locale === 'zh-CN'} onPick={() => { preferencePicked.current = true; setLocale('zh-CN') }}>简体中文</PreferenceItem>
          <PreferenceItem checked={locale === 'en'} onPick={() => { preferencePicked.current = true; setLocale('en') }}>English</PreferenceItem>
        </DropdownMenuGroup>
        <DropdownMenuGroup aria-label={t('外观', 'Appearance')}>
          <DropdownMenuLabel>{t('外观', 'Appearance')}</DropdownMenuLabel>
          <PreferenceItem checked={theme === 'system'} onPick={() => { preferencePicked.current = true; setTheme('system') }}>{t('跟随系统', 'Follow system')}</PreferenceItem>
          <PreferenceItem checked={theme === 'light'} onPick={() => { preferencePicked.current = true; setTheme('light') }}>{t('浅色', 'Light')}</PreferenceItem>
          <PreferenceItem checked={theme === 'dark'} onPick={() => { preferencePicked.current = true; setTheme('dark') }}>{t('深色', 'Dark')}</PreferenceItem>
        </DropdownMenuGroup>
        {canUseIcons && <DropdownMenuItem onClick={() => setIconsOpen(true)}>
          {t('渠道图标', 'Channel icons')}
        </DropdownMenuItem>}
        {saveFailed && <>
          <p role="alert" className="m-0 px-1.5 text-min text-neg">{t('偏好已应用，未保存。', 'Preferences applied but not saved.')}</p>
          <DropdownMenuItem closeOnClick={false} onClick={() => { preferencePicked.current = true; retrySave() }}>
            {t('重试保存偏好', 'Retry saving preferences')}
          </DropdownMenuItem>
        </>}
        {saveRetrying && <p role="status" className="m-0 px-1.5 text-min text-ink-3">{t('正在重新保存偏好…', 'Retrying preference save…')}</p>}
        {!appearanceOnly && <>
          <DropdownMenuGroup aria-busy={listing.busy || pending} aria-label={t('账本', 'Ledgers')}>
            <DropdownMenuLabel>{t('账本', 'Ledgers')}</DropdownMenuLabel>
            {listing.error && <>
              <p role="alert" className="m-0 px-1.5 text-min text-neg">{listing.error}</p>
              <DropdownMenuItem closeOnClick={false} onClick={listing.retry}>{t('重试读取账本', 'Retry loading ledgers')}</DropdownMenuItem>
            </>}
            {!listing.data && listing.busy && <DropdownMenuItem disabled>{t('正在读取账本…', 'Loading ledgers…')}</DropdownMenuItem>}
            {listing.data && items.length === 0 && <DropdownMenuItem disabled>{t('没有可切换的账本', 'No other ledgers')}</DropdownMenuItem>}
            {items.map(workspace => {
              const current = workspace.id === listing.data?.current
              return <DropdownMenuItem key={workspace.id} closeOnClick={false}
                disabled={current || pending || Boolean(listing.error)}
                onClick={() => switchTo(workspace.id)}>
                <span className="min-w-0 flex-1 whitespace-normal [overflow-wrap:anywhere]">{workspace.name}</span>
                {current && <span className="shrink-0 text-min text-ink-3">{t('正在用', 'Current')}</span>}
              </DropdownMenuItem>
            })}
            {pending && <p role="status" className="m-0 px-1.5 text-min text-ink-3">{t('正在切换账本…', 'Switching ledgers…')}</p>}
            {failure && <p role="alert" className="m-0 px-1.5 text-min text-neg">{failure}</p>}
          </DropdownMenuGroup>
          {listing.data && !listing.data.public_demo && (permission.data
            ? <DropdownMenuItem disabled={pending} onClick={() => setManage(true)}>{t('管理账本…', 'Manage ledgers…')}</DropdownMenuItem>
            : permission.error && <DropdownMenuItem closeOnClick={false} onClick={permission.retry}>{t('重试读取管理权限', 'Retry loading permissions')}</DropdownMenuItem>)}
          {canUseMcp && <DropdownMenuItem disabled={pending} onClick={() => setMcpOpen(true)}>
            {t('AI 连接（MCP）', 'AI connection (MCP)')}
          </DropdownMenuItem>}
        </>}
        {updates && <DropdownMenuItem onClick={() => { setNotice(null); setAbout(true) }}>
          {t('关于 incake', 'About incake')}
          {updates.latest && <span className="ml-auto text-min">{t('有新版本', 'Update available')}</span>}
        </DropdownMenuItem>}
      </DropdownMenuContent>
    </DropdownMenu>

    {canUseMcp && mcpOpen && <McpSettings onClose={() => setMcpOpen(false)}/>}
    {updates && about && <Dialog open={about} onOpenChange={setAbout}>
      <DialogContent className="sm:max-w-sm">
        <DialogHeader><DialogTitle>incake {updates.version}</DialogTitle></DialogHeader>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={updates.automatic} disabled={checking}
            onChange={e => void update(e.target.checked ? 'enable' : 'disable')}/>
          {t('每天自动检查应用更新', 'Check for app updates daily')}
        </label>
        {updates.latest && <p className="text-sm">{t('发现新版本', 'New version')} {updates.latest}</p>}
        {notice && <p role="status" className="text-sm">{notice === 'failed'
          ? t('操作失败，请稍后重试。', 'Could not complete this action. Try again later.')
          : t('已是最新版本', 'Up to date')}</p>}
        <div className="flex flex-wrap gap-2">
          <Button size="sm" disabled={checking} variant="secondary" onClick={() => void update('check')}>
            {t('检查应用更新', 'Check for app updates')}
          </Button>
          {updates.latest && <Button size="sm" disabled={checking} onClick={() => void update('open')}>
            {t('查看更新内容与下载', 'Release notes and download')}
          </Button>}
        </div>
      </DialogContent>
    </Dialog>}
    {iconsOpen && <Dialog open={iconsOpen} onOpenChange={setIconsOpen}>
      <DialogContent scrollable>
        <DialogHeader><DialogTitle>{t('渠道图标', 'Channel icons')}</DialogTitle></DialogHeader>
        <IconPreferences/>
      </DialogContent>
    </Dialog>}
    {manage && <Dialog open={manage} onOpenChange={setManage}>
      <DialogContent scrollable className="sm:max-w-lg">
        <DialogHeader><DialogTitle>{t('管理账本', 'Manage ledgers')}</DialogTitle></DialogHeader>
        <WorkspaceSettings />
      </DialogContent>
    </Dialog>}
  </>
}

function PreferenceItem({ checked, onPick, children }: { checked: boolean; onPick: () => void; children: string }) {
  return <DropdownMenuItem role="menuitemradio" aria-checked={checked} closeOnClick={false} onClick={onPick}>
    <span className="w-4 shrink-0">{checked && <Check aria-hidden="true"/>}</span>{children}
  </DropdownMenuItem>
}
