import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { mkdtemp, rm } from 'node:fs/promises'
import { readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'
import { createServer } from '../web/node_modules/vite/dist/node/index.js'
import tailwindcss from '../web/node_modules/@tailwindcss/vite/dist/index.mjs'
import { connectCdp, listenOnRandomPort, ownBrowser } from './frontend_alipayhk_runner.mjs'

const harness = String.raw`
import React, { act } from 'react'
import { createRoot } from 'react-dom/client'
import { AppearanceProvider } from '/src/i18n.tsx'

import { NewEntryButton } from '/src/components/EntryDialog.tsx'
import { AddAccount } from '/src/components/setup/AddAccount.tsx'
import { AccountLifecycle } from '/src/components/AccountLifecycle.tsx'
import { AccountSelect } from '/src/components/AccountSelect.tsx'
import { bankTitle } from '/src/components/setup/AccountBanks.tsx'
import { SettingsMenu } from '/src/components/layout/SettingsMenu.tsx'
const bundled=${JSON.stringify(JSON.parse(readFileSync(new URL('../core/adapters/csv_trials.json',import.meta.url),'utf8')).formats)}
for(const row of bundled) row.can_import=row.template.columns.identity_check==null&&row.format_id!=='wise-timestamp'
bundled.find(row=>row.format_id==='trial-firefly-5a9e3861287f').alias_of='trial-bank2ynab-38c259ab1fea'
import { invalidateReadPaths, invalidateReads } from '/src/api/readCache.ts'
import '/src/styles/theme.css'
window.IS_REACT_ACT_ENVIRONMENT = true
const root = createRoot(document.querySelector('#root'))
const render = node => act(async () => root.render(node && <AppearanceProvider>{node}</AppearanceProvider>))
const tick = () => new Promise(resolve => setTimeout(resolve, 10))
const check = (ok, reason) => { if (!ok) throw Error(reason + ' ' + document.body.innerText) }
const has = part => document.body.innerText.includes(part)
const find = (text, selector = 'button', scope = document) => [...scope.querySelectorAll(selector)].find(n =>
  n.textContent.trim() === text && !n.closest('[inert],[data-closed]'))
const click = async el => { check(el, 'Missing control'); await act(async () => el.click()) }
async function until(test) {
  for (let i=0; i<100; i++) { if (test()) return; await act(tick) }
  check(false,'Timed out')
}

const dialog = () => [...document.querySelectorAll('[role=dialog][data-open]')].at(-1)
const field = label => dialog()?.querySelector('[aria-label="'+label+'"]')
async function type(input,value) {
  check(input, 'Missing input')
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,value)
    input.dispatchEvent(new InputEvent('input',{bubbles:true,data:value,inputType:'insertText'}))
  })
}
async function select(label,value) {
  await click(field(label))
  await until(() => find(value,'[role=option]'))
  await click(find(value,'[role=option]'))
  await act(tick)
}


const native={id:'boc',name:'中国银行',name_en:'Bank of China',region:'国内',kind:'file',instance_mode:'tail',role:'source',needs:[]}
const options={rev:'r1',currencies:['GBP','SGD','USD','EUR','CNY'],products:['deposit','credit_card'],accounts:[]}
const list=()=>dialog()?.querySelectorAll('[data-bank]')??[]
const choose=async id=>click(dialog()?.querySelector('[data-bank="'+id+'"]'))
const back=async()=>{await click(find('返回银行列表'));await until(()=>list().length>0)}
const input=()=>dialog()?.querySelector('input[type=file]')
async function file(name='test.csv'){
 const t=new DataTransfer()
 t.items.add(new File(['synthetic'],name))
 const current=input()
 check(current&&!current.disabled,'File not selectable')
 current.files=t.files
 await act(async()=>current.dispatchEvent(new Event('change',{bubbles:true})))
}
const button=()=>find('添加账户并导入')
const calls=[]
let saves=0,intercept=()=>undefined
const multi=[{currency:'EUR',transaction_count:1,inflow:'100',outflow:'0'},
 {currency:'USD',transaction_count:1,inflow:'0',outflow:'100'}]
function preview(data,many=false){
 const code=data.currency||'GBP'
 const base={can_save:true,name:data.name,month:data.month||'2026-08',months:['2026-07','2026-08'],product:data.product||'deposit',
   currency_mode:many?'multi':'single',currencies:many?['EUR','USD']:[code],identity_hint:null,preview_token:'proof-'+data.name,
   statement_summary:{currency:many?null:code,transaction_count:2,format_id:data.format_id,file_sha256:'sample',
      ...(many?{currency_totals:multi}:{inflow:'100.00',outflow:'100.00'})}}
 return {...base,entries:[{row:1,booking_date:base.month+'-17',account_delta:'100',description:'Salary',currency:many?'EUR':code},
  {row:2,booking_date:base.month+'-18',account_delta:'-100',description:'Lunch',currency:many?'USD':code}]}
}
const confirmations=()=>calls.filter(c=>c.path==='/registration-confirm')
window.fetch=async(url,init={})=>{
 const path=url.replace('/api/statement-formats','')
 const data=init.body instanceof FormData?Object.fromEntries(init.body):{}
 calls.push({path,data})
 const custom=intercept(path,data,init)
 if(custom)return custom
 if(path==='/trials')return Response.json({ready:true,digest:'sig',formats:bundled,sources:{}})
 if(path==='/registration-preview')return Response.json(preview(data,!!data.channel))
 if(path==='/registration-confirm')return Response.json({...preview(data,!!data.channel),account_id:'acct-0005'},{status:201})
 throw Error('Unexpected path '+path)
}
const preference = label => find(label, '[role=menuitemradio]')
window.openAppearanceSettings = async () => {
  await render(null)
  await render(<SettingsMenu appearanceOnly/>)
  await click(document.querySelector('button[aria-label="设置"]'))
  await until(() => preference('浅色'))
  await act(async () => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))))
}
window.pickAppearance = label => click(preference(label))
window.closeAppearanceSettings = async () => { await render(null) }
window.appearanceIsChecked = label => preference(label)?.getAttribute('aria-checked') === 'true'

window.entryFunding=async retryRegistration=>{
 let unavailable=true, catalogOffline=true, optionReads=0
 await render(null);await act(async()=>invalidateReads(true))
 calls.length=0
 localStorage.setItem('ledger.appearance',JSON.stringify({locale:'en',theme:'light'}))
 const registrations=[]
 intercept=(path,data,init)=>{
  if(path==='/api/setup/managed-accounts'){
   registrations.push(JSON.parse(init.body))
   return registrations.length===1?Response.json({},{status:503}):Response.json({...registrations[0],account_id:'acct-0005'})
  }
  if(path==='/api/accounts')return Response.json({groups:[]})
  if(path==='/api/catalog')return catalogOffline?Response.json({},{status:503}):Response.json({channels:[native]})
  if(path==='/api/setup?view=accounts')return Response.json({assets:[],managed_accounts:options,
   initialization:{mode:'own',status:'ready',required:false,next_action:null}})
  if(!path.startsWith('/api/corrections/options?'))return
  optionReads++
  if(unavailable)return Response.json({detail:'Options offline'},{status:503})
  return Response.json({capabilities:{},manual_options:{
   kind:'expense',kinds:[{value:'expense',label:'Expense'}],currency:'CNY',currencies:['CNY'],
   source_accounts:registrations.length||confirmations().length?[{account:'Assets:Bank',name:'Bank',allowed:true}]:[],
   categories:[],validation_issues:[],required_fields:[],
  }})
 }
 await render(<NewEntryButton onDone={()=>{}}/>)
 await click(find('Add transaction'))
 await until(()=>find('Reload options'))
 check(!find('Add account')&&!calls.some(c=>c.path==='/api/catalog'),'Read failure treated as an empty account list')
 unavailable=false
 await click(find('Reload options'))
 await until(()=>find('Retry'))
 const amount=()=>document.querySelector('input[inputmode=decimal]')
 await type(amount(),'39.95')
 catalogOffline=false
 await click(find('Retry'))
 await until(()=>find('Add account'))
 check(amount().value==='39.95'&&has('Check the date')&&dialog().scrollWidth<=dialog().clientWidth,'Retry lost draft or guidance')
 await click(find('Add account'))
 await until(()=>list().length)
 check(!find('Register cash, loans or fixed assets'),'Navigation would discard the entry')
 await click(find('Close','button',dialog()))
 await until(()=>find('Add account'))
 check(amount().value==='39.95','Cancel discarded draft')
 await click(find('Add account'))
 await until(()=>list().length)
 if(retryRegistration){
  await click(find('Add another bank or institution'))
  await select('Account type','Deposit account')
  await type(dialog().querySelector('[data-init-name]'),'Travel')
  await select('Currency','CNY')
  await click(find('Add'))
  await until(()=>find('Retry'))
  await click(find('Close','button',dialog()))
  await until(()=>find('Verify account'))
  await act(async()=>invalidateReadPaths('/api/corrections/options'))
  await until(()=>has('Select account')&&!has('Check the date'))
  await click(find('Verify account'))
  await until(()=>find('Retry'))
  await click(find('Retry'))
  check(registrations[0]?.request_id&&registrations[0].request_id===registrations[1]?.request_id,'Retry lost registration identity')
 }else{
  await choose('native-boc')
  await file('test.pdf')
  await until(()=>find('Add account and import')&&!find('Add account and import').disabled)
  const before=optionReads
  await act(async()=>invalidateReadPaths('/api/corrections/options'))
  await until(()=>optionReads>before)
  check(has('test.pdf'),'Refresh discarded the selected statement')
  await until(()=>find('Add account and import')&&!find('Add account and import').disabled)
  await click(find('Add account and import'))
 }
 await until(()=>has('Select account')&&!has('Check the date')&&!find('Add account')&&!find('Verify account'))
 check(amount().value==='39.95'&&find('Save transaction').disabled,'Draft lost or saved without selecting a bank')
 await render(null)
}
window.runCases=async()=>{
 const cases=[]
 async function scenario(name,fn,cat=[native]){
  await render(null);await act(async()=>invalidateReads(true))
  calls.length=0;saves=0;intercept=()=>undefined
  localStorage.setItem('ledger.appearance',JSON.stringify({locale:'zh-CN',theme:'light'}))
  try{
   await render(<AddAccount st={{assets:[],managed_accounts:options}} cat={cat} onAdded={()=>saves++}/>)
   await click(find('添加账户'));await until(()=>list().length===176+cat.length)
   await fn()
   cases.push({name})
  }catch(e){cases.push({name,error:String(e.stack||e).slice(0,1200)})}
 }
 await scenario('One bank search includes native and importable formats only',async()=>{
  check(!has('社区 CSV')&&!has('查找账单格式')&&!has('仅预览'),'Source controls exposed')
  check(![...list()].some(e=>['trial-firefly-676d752e2435','trial-firefly-4ad4646276c5'].includes(e.dataset.bank)),'Ambiguous rule')
  const q=field('银行或机构')
  await type(q,'新加坡 汇丰')
  check(list().length===2&&has('储蓄账户')&&has('信用卡'),'Chinese alias mismatch')
  await choose('sg-hsbc-savings')
  await click(find('查看示例'));check(dialog().querySelectorAll('th').length===4&&!has('列的用途'),'Wrong example')
  await back();check(field('银行或机构').value==='新加坡 汇丰','Lost browsing position')
  await choose('sg-hsbc-savings');await file('bad.pdf')
  check(has('非空')&&!button(),'Wrong format accepted')
  await back();check(!field('银行或机构').value,'Old selection remains')
  await choose('native-boc')
  check(!has('bad.pdf')&&!has('移除文件')&&!button()&&input().accept.includes('.pdf'),'File crossed banks')
  check(calls.every(c=>c.path==='/trials'),'Read or wrote unexpectedly')
 })
 await scenario('Account type filters keep the search, focus and institution icons',async()=>{
  const category = label => find(label,'button[aria-pressed]',dialog())
  const filter = async label => {
   await click(category(label))
   check(category(label).getAttribute('aria-pressed')==='true','Filter is not selected')
  }
  const row = id => [...list()].find(item => item.dataset.bank===id)
  const english = (_zh, en) => en
  for(const format of bundled.filter(item=>item.can_import)){
   check(Boolean(bankTitle(format,english).category),'Missing category for '+format.format_id)
  }
  const hsbc = bundled.find(format=>format.format_id==='sg-hsbc-card')
  const renamed = bankTitle({...hsbc,name:'SG statement export'},english)
  check(renamed.category==='card'&&renamed.product==='credit_card','Renaming the format changed its classification')
  const unknown = bankTitle({...hsbc,format_id:'future-format',name:'New credit card'},english)
  check(!unknown.category&&!unknown.product,'An untagged format was categorized from its name')
  check(row('trial-firefly-7e52bda489dd')?.querySelector('[data-slot="badge"]'),'Missing Capital One category badge')
  await filter('支付钱包')
  check(row('native-alipay_cn')?.querySelector('.lucide-wallet')&&!row('native-boc'),'Wallet filter or icon is incorrect')
  check(row('trial-bank2ynab-0aec3eab7799')?.querySelector('.lucide-wallet'),'NETELLER is missing from payment wallets')
  await filter('投资与加密')
  check(row('native-kraken')?.querySelector('.lucide-coins')&&!row('native-boc'),'Crypto filter or icon is incorrect')
  for(const id of ['trial-bank2ynab-e584a170d0c4','trial-firefly-70e8894427f4']){
   check(row(id)?.querySelector('.lucide-chart-no-axes-combined'),'Known investment format is missing from its filter')
  }
  await filter('信用卡')
  check(row('trial-firefly-425277d6f1ea')?.querySelector('.lucide-credit-card'),'DKB legacy credit card was misclassified')
  check(!row('trial-firefly-71193c996ae0'),'DKB checking was classified as a credit card')
  const search = field('银行或机构')
  await type(search,'Capital One')
  check(row('trial-firefly-7e52bda489dd')?.querySelector('.lucide-credit-card'),'Capital One Canada is missing from credit cards')
  await type(search,'')
  await filter('投资与加密')
  await type(search,'新加坡 汇丰')
  check(has('没有匹配的机构')&&find('添加其他银行或机构'),'No-match state removed the manual entry')
  await filter('信用卡')
  check(list().length===1&&list()[0].dataset.bank==='sg-hsbc-card','Credit card search included deposits')
  check(list()[0].querySelector('.lucide-credit-card'),'Credit card icon is missing')
  await act(async()=>field('银行或机构').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true})))
  check(document.activeElement===list()[0],'ArrowDown did not focus the filtered result')
  await choose('sg-hsbc-card')
  await back()
  check(category('信用卡').getAttribute('aria-pressed')==='true'&&field('银行或机构').value==='新加坡 汇丰'
    &&document.activeElement===list()[0],'Returning from a format lost the filter, search or focus')
  await filter('银行与机构')
  check(list().length===1&&list()[0].dataset.bank==='sg-hsbc-savings','Bank filter included credit cards')
  await filter('全部')
  check(list().length===2,'All did not restore both matches')
  check(calls.every(c=>c.path==='/trials'),'Browsing triggered an unexpected request')
 },[native,
    {...native,id:'alipay_cn',name:'支付宝',name_en:'Alipay'},
    {...native,id:'kraken',name:'Kraken',kind:'api'}])
 await scenario('Wise and TransferWise show only the native channel',async()=>{
  for(const term of ['Wise','TransferWise']){
   await type(field('银行或机构'),term)
   check(list().length===1&&list()[0].dataset.bank==='native-wise','Duplicate or missing Wise')
  }
 },[native,{...native,id:'wise',name:'Wise',name_en:'Wise',kind:'api',instance_mode:'singleton'}])
 await scenario('Shared layouts appear once in both filters and require a product',async()=>{
  const filter=label=>click(find(label,'button[aria-pressed]',dialog()))
  const td='trial-bank2ynab-38c259ab1fea'
  const shared=[td,'trial-firefly-26b826207b5d','trial-firefly-0fe51bf8c9ce','trial-bank2ynab-8b60d4b6bcbf']
  await type(field('银行或机构'),'TD Canada Trust')
  check(list().length===1&&list()[0].dataset.bank===td,'Duplicate TD choices')
  await type(field('银行或机构'),'')
  for(const label of ['全部','银行与机构','信用卡']){
   await filter(label)
   for(const id of shared)check([...list()].filter(el=>el.dataset.bank===id).length===1,'Missing or duplicated '+id)
  }
  await type(field('银行或机构'),'TD Visa')
  check(list().length===1,'TD not found in credit cards')
  await choose(td);await file();await select('币种','CNY')
  check(button().disabled&&field('账户类型')&&!calls.some(c=>c.path==='/registration-preview'),'Filter decided the product')
  await select('账户类型','存款账户')
  await until(()=>!button().disabled)
  check(field('账户名称').value==='TD Canada Trust 存款账户','Ambiguous deposit name')
  await file('second.csv')
  check(button().disabled&&field('账户类型').textContent.includes('选择类型'),'Reused previous product')
  await type(field('账户名称'),'旅行卡')
  await select('账户类型','信用卡')
  await until(()=>!button().disabled)
  await click(button());await until(()=>saves===1)
  const sent=confirmations()[0].data
  check(sent.product==='credit_card'&&sent.name==='旅行卡'&&sent.format_id===td,'Wrong product or overwritten nickname')
 })
 await scenario('Bank names and suffixes survive renaming without repeating the title',async()=>{
  const bank={name:'中国银行',name_en:'Bank of China',tail:'1234'}
  const account={id:'acct-0001',type:'bank',currency:'CNY',bank,name:'工资卡',status:'active',
    source:{kind:'channel',channel:'boc',tail:bank.tail},directory:{kind:'product',group:'bank'},
    capabilities:{can_book:true,can_rename:true},beancount_accounts:[]}
  const show=async name=>{
   await render(<AccountLifecycle accounts={[{...account,name}]} onChanged={()=>{}}/>)
   return document.querySelector('[data-account-row]').innerText.replace(/\s+/g,' ')
  }
  const text=await show(account.name)
  check(text.includes('工资卡 中国银行 尾号 1234'),'Missing bank identity')
  for(const title of ['中国银行 1234','Bank of China 1234','中国银行工资卡 1234']){
   const row=await show(title)
   check(!row.includes('尾号')&&row.split('中国银行').length<3&&!row.includes('1234 中国银行'),'Duplicate bank information')
  }
  check((await show('工资卡 1234')).includes('1234 中国银行'),'Missing bank with existing tail')
  check((await show('中国银行工资卡')).includes('尾号 1234'),'Missing suffix')
  await render(<AccountSelect accounts={[account]} value={account.id} onChange={()=>{}} placeholder="账户"/>)
  check(document.body.innerText.replace(/\s+/g,' ').includes('工资卡 中国银行 尾号 1234'),'Selector lost bank identity')
 })
 await scenario('Currency selection, fresh preview and explicit one-step create',async()=>{
  await choose('sg-hsbc-savings');await file()
  check(button()?.disabled&&field('币种')&&!field('目标账户'),'Single currency not required')
  await select('币种','SGD')
  await until(()=>button()&&!button().disabled)
  check(has('Lunch')&&has('SGD')&&!confirmations().length,'Incomplete preview')
  await type(field('账户名称'),'旅行储蓄')
  check(button().disabled,'Old result still valid')
  await until(()=>!button().disabled)
  await select('账单月份','2026-07')
  await until(()=>!button().disabled&&has('07-17'))
  await click(button());await until(()=>saves===1)
  const sent=confirmations()
  check(sent.length===1&&sent[0].data.preview_token==='proof-旅行储蓄'&&sent[0].data.currency==='SGD'
    &&sent[0].data.month==='2026-07'&&!sent[0].data.account_id,'Wrong statement receipt')
 })
 await scenario('Multi-currency PDF never asks to collapse the account into one currency',async()=>{
  await choose('native-boc');await file('test.pdf')
  await until(()=>button()&&!button().disabled)
  check(!field('币种')&&has('USD')&&has('EUR')&&!has('200.00'),'Mixed units')
  await click(button());await until(()=>saves===1)
  const sent=confirmations()[0].data
  check(sent.channel==='boc'&&!sent.currency&&!sent.format_id&&!sent.product,'Leaked CSV fields into native registration')
 })
 await scenario('Reject changed bank, mixed totals and untrusted receipts',async()=>{
  intercept=(p,d)=>p==='/registration-preview'?Response.json({...preview(d),name:'another'}):undefined
  await choose('sg-hsbc-savings');await file();await select('币种','SGD')
  await until(()=>has('无法读取账单'))
  check(button().disabled&&!confirmations().length,'Mismatched preview accepted')
  await back();await choose('native-boc')
  intercept=(p,d)=>p==='/registration-preview'?Response.json({...preview(d,true),statement_summary:{currency:null,transaction_count:2,currency_totals:[multi[0],multi[0]]}}):undefined
  await file('other.pdf');await until(()=>has('无法读取账单'))
  check(button().disabled&&!confirmations().length,'Unbalanced summary accepted')
  intercept=(p,d)=>p==='/registration-confirm'?Response.json({...preview(d,true),account_id:'acct-0005',month:'2025-01'}):undefined
  await click(find('重试'));await until(()=>!button().disabled);await click(button())
  await until(()=>has('结果待核实'));check(!saves&&button().disabled,'Bad receipt permitted re-submit')
 })
 await scenario('Conflicting directions require explicit review; returning clears the entire draft',async()=>{
  intercept=(p,d)=>p==='/registration-preview'?Response.json({...preview(d),format_conflicts:[{format_id:'other',name:'Other',fields:['direction']}]}):undefined
  await choose('sg-hsbc-savings');await file();await select('币种','SGD')
  await until(()=>has('颠倒收支'));check(button().disabled,'Conflict silently accepted')
  await click(dialog().querySelector('[role=checkbox]'))
  check(!button().disabled,'Explicit choice ignored')
  await back();await choose('sg-hsbc-card')
  check(!button()&&!has('test.csv')&&!field('币种')&&!confirmations().length,'File reused across accounts')
 })
 return cases
}
`
test('Account registration in an isolated browser', { timeout: 60000 }, async t => {
  const web = fileURLToPath(new URL('../web/', import.meta.url))
  const executable = process.env.LEDGER_TEST_BROWSER
  assert.ok(executable, 'Set LEDGER_TEST_BROWSER to an installed Chromium browser')
  const work = await mkdtemp(path.join(tmpdir(), 'ledger-first-statement-'))
  const controller = new AbortController()
  const deadline = setTimeout(() => controller.abort(Error('Account registration browser deadline')), 55000)
  let server, lifecycle, socket, cdp
  t.after(async () => {
    clearTimeout(deadline)
    await lifecycle?.stop(cdp); cdp?.close(); socket?.close(); await server?.close()
    await rm(work, { recursive:true, force:true, maxRetries:5 })
  })
  server = await createServer({ configFile:false, root:web, cacheDir:path.join(work, 'vite'), logLevel:'error',
    resolve:{ alias:{ '@':path.join(web, 'src') } }, plugins:[tailwindcss(), {
      name:'first-statement-recovery', resolveId:id => id === '/first-statement-harness.tsx' ? id : null,
      load:id => id === '/first-statement-harness.tsx' ? harness : null,
      configureServer(s) { s.middlewares.use('/first-statement-test', (_req, res) => {
        res.setHeader('Content-Type', 'text/html')
        res.end('<div id="root"></div><script type="module" src="/first-statement-harness.tsx"></script>')
      }) },
    }], server:{ host:'127.0.0.1', port:0, watch:null, hmr:false } })
  const { port } = await listenOnRandomPort(server)
  const browser = spawn(executable, ['--headless=new', '--disable-gpu', '--no-first-run', '--no-default-browser-check',
    '--disable-background-networking', '--use-mock-keychain', '--password-store=basic', '--remote-debugging-port=0', '--user-data-dir=' + path.join(work, 'profile'), 'about:blank'],
    { windowsHide:true, stdio:['ignore', 'ignore', 'pipe'] })
  const failure = (message, cause) => new Error(message, cause ? { cause } : undefined)
  lifecycle = ownBrowser(browser, controller.signal, failure)
  socket = new WebSocket(await lifecycle.endpoint)
  cdp = connectCdp(socket, controller.signal, failure); await cdp.opened
  const { targetId } = await cdp.send('Target.createTarget', { url:'about:blank' })
  const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten:true })
  await cdp.send('Emulation.setDeviceMetricsOverride', { width:390, height:800, deviceScaleFactor:1, mobile:false }, sessionId)
  const navigate = await cdp.send('Page.navigate', { url:'http://127.0.0.1:' + port + '/first-statement-test' }, sessionId)
  assert.ok(!navigate.errorText, navigate.errorText)
  const evaluate = async expression => {
    const out = await cdp.send('Runtime.evaluate', { expression, awaitPromise:true, returnByValue:true }, sessionId)
    assert.ok(!out.exceptionDetails, JSON.stringify(out.exceptionDetails))
    return out.result.value
  }
  for (let i = 0; !await evaluate('typeof window.runCases === "function"'); i++) {
    assert.ok(i < 100, 'Account registration harness did not load')
    await new Promise(resolve => setTimeout(resolve, 100))
  }
  await t.test('Register a funding account without losing the manual entry draft', () => evaluate('window.entryFunding(false)'))
  await t.test('Retry an uncertain registration after a funding account appears', () => evaluate('window.entryFunding(true)'))
  for (const row of await evaluate('window.runCases()')) await t.test(row.name, () => assert.equal(row.error, undefined, row.error))

  await t.test('Follow system updates the theme and persists the preference', async () => {
    const emulate = value => cdp.send('Emulation.setEmulatedMedia', {
      features: [{ name: 'prefers-color-scheme', value }],
    }, sessionId)
    const applied = () => evaluate('document.documentElement.dataset.theme')
    const stored = () => evaluate('JSON.parse(localStorage.getItem("ledger.appearance")).theme')
    const expectTheme = async expected => {
      for (let i=0; i<50; i++) {
        if (await applied() === expected) return
        await new Promise(resolve => setTimeout(resolve, 20))
      }
      assert.equal(await applied(), expected)
    }

    await emulate('dark')
    await evaluate('window.openAppearanceSettings()')
    assert.equal(await applied(), 'light')
    await evaluate('window.pickAppearance("跟随系统")')
    assert.equal(await applied(), 'dark')
    assert.equal(await stored(), 'system')
    assert.equal(await evaluate('window.appearanceIsChecked("跟随系统")'), true)
    await emulate('light')
    await expectTheme('light')
    assert.equal(await stored(), 'system')

    await evaluate('window.openAppearanceSettings()')
    assert.equal(await evaluate('window.appearanceIsChecked("跟随系统")'), true)
    await emulate('dark')
    await expectTheme('dark')
    await evaluate('window.pickAppearance("深色")')
    await emulate('light')
    await evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
    assert.equal(await applied(), 'dark')
    assert.equal(await stored(), 'dark')
    assert.equal(await evaluate('window.appearanceIsChecked("深色")'), true)
  })

  await t.test('Desktop bridge saves the system preference and restores the selection', async () => {
    await evaluate(`
      window.deviceAppearance = { locale: 'zh-CN', theme: 'light' }
      window.pywebview = { api: { appearance_preferences: async value => {
        if (value) window.deviceAppearance = value
        return window.deviceAppearance
      } } }
      window.openAppearanceSettings()
    `)
    await evaluate('window.pickAppearance("跟随系统")')
    assert.equal(await evaluate('window.deviceAppearance.theme'), 'system')
    await evaluate('window.openAppearanceSettings()')
    assert.equal(await evaluate('window.appearanceIsChecked("跟随系统")'), true)
    assert.equal(await evaluate('document.documentElement.dataset.theme'), 'light')
    await evaluate('window.closeAppearanceSettings()')
  })
})
