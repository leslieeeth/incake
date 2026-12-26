import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from '../web/node_modules/vite/dist/node/index.js'
import tailwindcss from '../web/node_modules/@tailwindcss/vite/dist/index.mjs'
import { connectCdp, listenOnRandomPort, ownBrowser } from './frontend_alipayhk_runner.mjs'

const command = "/demo/O'Neil/Library/Application Support/LedgerMCP/ledger-mcp"
const harness = String.raw`
import React from 'react'
import { flushSync } from 'react-dom'
import { createRoot } from 'react-dom/client'
import { AppearanceProvider } from '/src/i18n.tsx'
import { invalidateReads } from '/src/api/readCache.ts'
import { SettingsMenu } from '/src/components/layout/SettingsMenu.tsx'
import '/src/styles/theme.css'

const root = createRoot(document.querySelector('#root'))
const workspaces = [{ id:'main', name:'Primary', role:'primary', exists:true }, { id:'demo', name:'Demo', exists:true }]
window.fetch = async path => {
  if (path === '/api/workspaces') return Response.json({ public_demo:window.publicDemo, current:'demo', workspaces })
  if (path === '/api/ledgers') return Response.json({ ledgers:[] })
  throw Error('Unexpected request ' + path)
}
Object.defineProperty(navigator, 'clipboard', { value:{ writeText: async text => { window.copied = text } } })
const find = (text, selector='button') => [...document.querySelectorAll(selector)].find(node =>
  node.textContent.trim() === text && !node.closest('[inert],[hidden],[data-closed]'))
const dialog = () => document.querySelector('[role=dialog][data-open]')
async function waitFor(fn) {
  for (let i=0; i<100; i++) {
    if (fn()) return
    await new Promise(resolve => requestAnimationFrame(resolve))
  }
  throw Error('Missing ' + fn + ' in ' + document.body.innerText)
}
async function click(el) {
  if (!el || el.disabled) throw Error('Missing or disabled control in ' + document.body.innerText)
  el.click()
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
}
async function menu(mode = 'desktop', locale = 'zh-CN') {
  flushSync(() => root.render(null))
  invalidateReads(true)
  window.publicDemo = mode === 'public'
  localStorage.setItem('ledger.appearance', JSON.stringify({ locale, theme:'light' }))
  window.actions = []
  window.copied = null
  window.failCheck = false
  window.delayEnable = false
  window.failEnable = false
  let enabled = mode === 'legacy', access = enabled ? 'client' : 'read'
  window.pywebview = mode === 'web' ? undefined : { api:{ mcp_settings:async (action, value) => {
    if (mode === 'unsupported') return null
    if (action !== 'status') window.actions.push([action, value ?? null])
    if (action === 'enable') {
      if (window.failEnable) return {enabled:false, access:'read', error:'install'}
      if (window.delayEnable) await new Promise(resolve => { window.releaseEnable = resolve })
      enabled = true
    }
    if (action === 'disable') enabled = false
    if (action === 'access') access = value
    if (action === 'repair') window.failCheck = false
    return { enabled, access, command:enabled ? ${JSON.stringify(command)} : undefined,
      error:window.failCheck ? 'check' : undefined }
  } } }
  flushSync(() => root.render(<AppearanceProvider><SettingsMenu appearanceOnly={mode === 'appearance'}/></AppearanceProvider>))
  await click(document.querySelector('button[aria-label="' + (locale === 'en' ? 'Settings' : '设置') + '"]'))
  await waitFor(() => document.querySelector('[role=menu]'))
}
async function openMcp(locale, mode = 'desktop') {
  await menu(mode, locale)
  const item = () => find(locale === 'en' ? 'AI connection (MCP)' : 'AI 连接（MCP）', '[role=menuitem]')
  await waitFor(item)
  await click(item())
  await waitFor(() => dialog() && find(mode === 'legacy' ? '停用 MCP' : locale === 'en' ? 'Enable MCP' : '启用 MCP'))
}
window.ui = {
  menu, openMcp, find, dialog, waitFor,
  press: (label, selector) => click(find(label, selector)),
  choose: async label => {
    await click(dialog().querySelector('[role=combobox]'))
    await waitFor(() => find(label, '[role=option]'))
    await click(find(label, '[role=option]'))
  },
}
`

test('MCP in the desktop settings menu', { timeout:60000 }, async t => {
  const web = fileURLToPath(new URL('../web/', import.meta.url))
  const executable = process.env.LEDGER_TEST_BROWSER
  assert.ok(executable, 'Set LEDGER_TEST_BROWSER to an installed Chromium browser')
  const work = await mkdtemp(path.join(tmpdir(), 'incake-mcp-menu-'))
  const signal = AbortSignal.timeout(55000)
  let server, browser, socket, cdp
  t.after(async () => {
    await browser?.stop(cdp)
    cdp?.close()
    socket?.close()
    await server?.close()
    await rm(work, { recursive:true, force:true, maxRetries:5 })
  })
  server = await createServer({ configFile:false, root:web, cacheDir:path.join(work, 'vite'), logLevel:'error',
    resolve:{ alias:{ '@':path.join(web, 'src') } }, server:{ host:'127.0.0.1', watch:null, hmr:false },
    plugins:[tailwindcss(), {
      name:'mcp-settings', resolveId:id => id === '/menu.tsx' ? id : null, load:id => id === '/menu.tsx' ? harness : null,
      configureServer(s) {
        s.middlewares.use('/static/InterVariable.woff2', (_req, res) => {
          res.setHeader('Content-Type', 'font/woff2')
          res.end(readFileSync(new URL('../scripts/webstatic/InterVariable.woff2', import.meta.url)))
        })
        s.middlewares.use('/settings-test', (_req, res) => {
          res.setHeader('Content-Type', 'text/html; charset=utf-8')
          res.end('<!doctype html><div id="root"></div><script type="module" src="/menu.tsx"></script>')
        })
      },
    }] })
  const { port } = await listenOnRandomPort(server)
  const fail = (message, cause) => new Error(message, { cause })
  browser = ownBrowser(spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0',
    '--user-data-dir=' + path.join(work,'profile'), 'about:blank'], { stdio:['ignore','ignore','pipe'] }), signal, fail)
  socket = new WebSocket(await browser.endpoint)
  cdp = connectCdp(socket, signal, fail)
  await cdp.opened
  const { targetId } = await cdp.send('Target.createTarget', { url:'about:blank' })
  const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten:true })
  const send = (method, params) => cdp.send(method, params, sessionId)
  const resize = width => send('Emulation.setDeviceMetricsOverride', { width, height:740, deviceScaleFactor:1, mobile:false })
  const evaluate = async expression => {
    const { result, exceptionDetails } = await send('Runtime.evaluate', { expression, awaitPromise:true, returnByValue:true })
    assert.ok(!exceptionDetails, exceptionDetails?.exception?.description)
    return result.value
  }
  const capture = async name => {
    if (!process.env.INCAKE_MEDIA) return
    await evaluate('Promise.all(document.getAnimations().map(a => a.finished.catch(()=>{})))')
    const { data } = await send('Page.captureScreenshot', { format:'png' })
    await writeFile(path.join(process.env.INCAKE_MEDIA, name+'.png'), Buffer.from(data, 'base64'))
  }
  const press = label => evaluate('ui.press(' + JSON.stringify(label) + ')')
  const text = () => evaluate('ui.dialog().innerText')
  await resize(960)
  const page = await send('Page.navigate', { url:'http://127.0.0.1:' + port + '/settings-test' })
  assert.ok(!page.errorText, page.errorText)
  for (let i=0; !await evaluate('Boolean(window.ui)'); i++) {
    assert.ok(i < 100, 'MCP settings harness did not load')
    await new Promise(resolve => setTimeout(resolve, 100))
  }

  await t.test('The MCP entry is limited to a supported desktop outside the public demo', async () => {
    for (const mode of ['web', 'unsupported', 'appearance', 'public']) {
      await evaluate('ui.menu("' + mode + '")')
      assert.doesNotMatch(await evaluate('document.body.innerText'), /MCP/)
      assert.deepEqual(await evaluate('actions'), [])
    }
  })

  await t.test('Enable read-only once from Settings, copy each client format and disable', async () => {
    await evaluate('ui.openMcp()')
    assert.match(await text(), /主账本/)
    assert.doesNotMatch(await text(), /复制|LedgerMCP/)
    assert.deepEqual(await evaluate('actions'), [])
    await capture('mcp-off')
    await press('启用 MCP')
    assert.match(await text(), /只读/)
    assert.equal(await evaluate('document.activeElement.getAttribute("aria-label")'), '主账本权限')
    await capture('mcp-on')
    await press('复制命令')
    assert.equal(await evaluate('copied'), "codex mcp add ledger-local -- '" + command.replaceAll("'", "'\\''") + "' --access configured")
    const config = { command, args:['--access','configured'] }
    await press('Claude Desktop')
    await press('复制配置')
    assert.deepEqual(JSON.parse(await evaluate('copied')), { mcpServers:{ 'ledger-local':config } })
    await press('其他')
    await press('复制配置')
    assert.deepEqual(JSON.parse(await evaluate('copied')), config)
    await evaluate('ui.choose("日常记账")')
    assert.match(await text(), /重新连接/)
    await press('检查安装')
    assert.match(await text(), /本机 MCP 安装正常/)
    await press('停用 MCP')
    assert.match(await text(), /启用 MCP/)
    assert.ok(await evaluate('document.activeElement === ui.find("启用 MCP")'))
    assert.doesNotMatch(await text(), /复制|LedgerMCP|安装正常/)
    assert.deepEqual(await evaluate('actions'), [['enable', null], ['access', 'daily'], ['check', null], ['disable', null]])
  })

  await t.test('Existing installations retain client-managed permissions until the user chooses a limit', async () => {
    await evaluate('ui.openMcp("zh-CN", "legacy")')
    assert.match(await text(), /跟随客户端/)
    assert.deepEqual(await evaluate('actions'), [])
    await evaluate('ui.choose("只读")')
    assert.match(await text(), /只读/)
    assert.doesNotMatch(await text(), /跟随客户端/)
    assert.match(await text(), /下方配置重新连接/)
    assert.deepEqual(await evaluate('actions'), [['access', 'read']])
  })

  await t.test('A pending enable cannot be repeated or expose unconfirmed settings', async () => {
    await evaluate('ui.openMcp()')
    await evaluate('window.delayEnable = true')
    await press('启用 MCP')
    assert.doesNotMatch(await text(), /复制|停用|LedgerMCP/)
    assert.ok(await evaluate('ui.find("启用 MCP")?.disabled'))
    await evaluate('window.releaseEnable(); ui.waitFor(() => ui.find("停用 MCP"))')
    assert.match(await text(), /只读/)
    assert.deepEqual(await evaluate('actions'), [['enable', null]])
  })

  await t.test('An unsuccessful installation can retry without claiming the bridge is active', async () => {
    await evaluate('ui.openMcp()')
    await evaluate('window.failEnable = true')
    await press('启用 MCP')
    assert.ok(await evaluate('ui.dialog().querySelector("[role=alert]")?.textContent'))
    assert.doesNotMatch(await text(), /复制|停用|LedgerMCP/)
    await evaluate('window.failEnable = false')
    await press('重试启用')
    assert.match(await text(), /只读/)
    assert.deepEqual(await evaluate('actions'), [['enable', null], ['enable', null]])
  })

  await t.test('A failed local check offers recovery and preserves the disable action', async () => {
    await evaluate('ui.openMcp()')
    await press('启用 MCP')
    await evaluate('window.failCheck = true')
    await press('检查安装')
    assert.ok(await evaluate('ui.dialog().querySelector("[role=alert]")?.textContent'))
    assert.equal(await evaluate('ui.find("停用 MCP")?.disabled'), false)
    await capture('mcp-repair')
    await press('修复安装')
    assert.equal(await evaluate('Boolean(ui.dialog().querySelector("[role=alert]"))'), false)
    assert.deepEqual(await evaluate('actions'), [['enable', null], ['check', null], ['repair', null]])
  })

  await t.test('Narrow English dialog keeps the configuration and permission controls in reach', async () => {
    await resize(360)
    await evaluate('ui.openMcp("en")')
    await press('Enable MCP')
    await evaluate('ui.choose("Daily entries and monthly drafts")')
    await press('Claude Desktop')
    assert.match(await text(), /Reconnect/)
    assert.ok(await evaluate('ui.dialog().scrollWidth <= ui.dialog().clientWidth'))
    await capture('mcp-en-narrow')
    await press('Copy configuration')
    assert.equal(JSON.parse(await evaluate('copied')).mcpServers['ledger-local'].command, command)
    await press('Disable MCP')
    assert.match(await text(), /Enable MCP/)
  })
})
