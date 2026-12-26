import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from '../web/node_modules/vite/dist/node/index.js'
import tailwindcss from '../web/node_modules/@tailwindcss/vite/dist/index.mjs'
import { connectCdp, listenOnRandomPort, ownBrowser } from './frontend_alipayhk_runner.mjs'

export async function componentBrowser(t, harness, width = 960) {
  const web = fileURLToPath(new URL('../web/', import.meta.url))
  const executable = process.env.LEDGER_TEST_BROWSER
  assert.ok(executable, 'Set LEDGER_TEST_BROWSER to an installed Chromium browser')
  const work = await mkdtemp(path.join(tmpdir(), 'incake-component-'))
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
      name:'component-test', resolveId:id => id === '/harness.tsx' ? id : null, load:id => id === '/harness.tsx' ? harness : null,
      configureServer(s) {
        s.middlewares.use('/static/InterVariable.woff2', (_req, res) => {
          res.setHeader('Content-Type', 'font/woff2')
          res.end(readFileSync(new URL('../scripts/webstatic/InterVariable.woff2', import.meta.url)))
        })
        s.middlewares.use('/component-test', (_req, res) => {
          res.setHeader('Content-Type', 'text/html; charset=utf-8')
          res.end('<!doctype html><div id="root"></div><script type="module" src="/harness.tsx"></script>')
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
  await resize(width)
  const page = await send('Page.navigate', { url:'http://127.0.0.1:' + port + '/component-test' })
  assert.ok(!page.errorText, page.errorText)
  for (let i=0; !await evaluate('Boolean(window.ui)'); i++) {
    assert.ok(i < 100, 'Component test harness did not load')
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  return { evaluate, resize, capture, send }
}
