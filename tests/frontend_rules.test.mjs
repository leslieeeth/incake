import assert from 'node:assert/strict'
import { test } from 'node:test'
import { componentBrowser } from './frontend_component_runner.mjs'

const harness = String.raw`
import React, { useState } from 'react'
import { createRoot } from 'react-dom/client'
import { flushSync } from 'react-dom'
import { App } from '/src/App.tsx'
import { WorkspaceGuard } from '/src/components/WorkspaceGuard.tsx'
import { AppearanceProvider } from '/src/i18n.tsx'
import { Toaster } from '/src/components/ui/toast.tsx'
import { TooltipProvider } from '/src/components/ui/tooltip.tsx'
import { RuleLearningFields } from '/src/components/transactions/RuleLearningFields.tsx'
import { invalidateReads } from '/src/api/readCache.ts'
import '/src/styles/theme.css'

const root = createRoot(document.querySelector('#root'))
const one = selector => [...document.querySelectorAll(selector)].find(e =>
  !e.closest('[inert],[hidden],[data-closed]') && e.getClientRects().length)
const button = label => [...document.querySelectorAll('button')].find(e =>
  e.textContent.trim() === label && !e.closest('[inert],[hidden],[data-closed]') && e.getClientRects().length)
const frame = () => new Promise(resolve => requestAnimationFrame(resolve))
async function waitFor(fn) {
  for (let i=0; i<200; i++) {
    const result = fn()
    if (result) return result
    await frame()
  }
  throw Error('Missing ' + fn + ' in ' + document.body.innerText)
}
async function click(get) {
  const target = await waitFor(() => { const e=get(); return e && !e.disabled && e })
  target.click()
  await frame(); await frame()
}
const press = label => click(() => button(label))
const hit = selector => click(() => one(selector))
async function type(selector,value) {
  const input = await waitFor(() => one(selector))
  input.focus()
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,value)
  input.dispatchEvent(new InputEvent('input',{ bubbles:true, data:value, inputType:'insertText' }))
  await frame()
}
const groups = [
  {side:'exp',cn_l1:'支出',rows:[{account:'Expenses:Books',cn_l2:'书籍'},{account:'Expenses:Food',cn_l2:'餐饮'}]},
  {side:'inc',cn_l1:'收入',rows:[{account:'Income:Royalties',cn_l2:'Author royalties'}]},
]
const book = {keywords:['山间书店'],account:'Expenses:Books',direction:'out',priority:0,effective_from:null}
let rows, revision
const list = () => ({ rev:'r'+revision, count:rows.length, rules:rows.map((r,index) => ({...r,index})) })
window.fetch = async (path, init={}) => {
  const json = (obj,status=200) => Response.json(obj,{status,headers:{'X-Incake-Workspace':'fixture'}})
  if (path==='/api/workspaces') return json({public_demo:false,current:'main',workspaces:[{id:'main',role:'primary',exists:true}]})
  if (path==='/api/setup?view=accounts') return json({accounts:[],managed_accounts:{accounts:[]},
    initialization:{mode:'own',status:'ready',required:false,next_action:null},functional_currency:'CNY'})
  if (path==='/api/months?view=navigation') return json({months:[],current:null})
  if (path==='/api/accounts') return json({groups})
  if (path==='/api/rules' && !init.method) return json(list())
  const data = JSON.parse(init.body || '{}')
  if (path==='/api/queue/2026-08/rule-preview') {
    window.preview = data
    return json({samples:[],total:0,effective:0,taken_by_higher:0,taken_by_same_earlier:0,duplicate_rule:true,...window.duplicate})
  }
  const method = init.method
  if (!path.startsWith('/api/rules') || !['POST','PATCH','DELETE'].includes(method)) throw Error('Unexpected '+path)
  window.writes.push({method,path,data})
  const rev = method==='DELETE' ? new URL(path,location.href).searchParams.get('rev') : data.rev
  if (rev !== list().rev) return json({reason:'conflict',rules:list(),rev:list().rev},409)
  const index = Number(path.split('/')[3]?.split('?')[0])
  const {rev:_, keyword, ...changes} = data
  if (method==='POST') {
    const existing = rows.findIndex(row => row.account===data.account && row.keywords.length===1 && row.keywords[0]===keyword)
    if (existing>=0) return json({reason:'duplicate_rule',field:'keywords',index:existing,detail:'已存在相同的规则'},400)
    rows.push({...book, keywords:[keyword], ...changes})
  } else if (method==='PATCH') {
    rows[index]={...rows[index],...changes,direction:changes.account?.startsWith('Income:')?'in':rows[index].direction}
  } else {
    const deleted = list().rules[index]
    rows.splice(index,1)
    revision++
    return json({deleted,rev:list().rev,count:rows.length})
  }
  revision++
  return json(list())
}
function Review() {
  const [blocked,setBlocked] = useState(false)
  const [teach, setTeach] = useState(false)
  const [keyword, setKeyword] = useState('')
  return <main data-blocked={blocked}><RuleLearningFields onBlocked={setBlocked} month="2026-08" groupId="payment" queueRev="q1" allowed disabled={false}
    ruleTarget="Expenses:Books" teach={teach} keyword={keyword} onToggle={setTeach} onKeyword={setKeyword}/></main>
}
async function open(mode='empty', locale='zh-CN') {
  flushSync(() => root.render(null))
  history.replaceState(null,'','/app/overview')
  invalidateReads(true)
  localStorage.setItem('ledger.appearance', JSON.stringify({locale,theme:'light'}))
  rows = mode==='empty' ? [] : [{...book,enabled:mode!=='paused'}]
  if (mode==='legacy') rows[0]={...book,enabled:false,effective_from:'2026-10'}
  if (mode==='many') rows.unshift(...Array.from({length:20},(_,i)=>({...book,keywords:['Test shop '+i]})))
  revision=1
  window.writes=[]
  root.render(<AppearanceProvider><Toaster><TooltipProvider><WorkspaceGuard>
    {mode==='review' ? <Review/> : <App/>}
  </WorkspaceGuard></TooltipProvider></Toaster></AppearanceProvider>)
  if (mode==='review') return hit('input[type=checkbox]')
  if (innerWidth<1024) {
    await waitFor(() => one('[data-app-topbar]'))
    await frame(); await frame()
    await hit('[aria-label="Open navigation"],[aria-label="打开导航"]')
  }
  await hit('[data-primary-nav=rules]')
  await waitFor(() => button(locale==='en'?'Add rule':'新增规则'))
}
window.ui = {open,press,hit,type,one,button,waitFor,list,stale(){ revision++; rows=[{...book,keywords:['别处更新']}] }}
`

test('Categorization rules from Advanced', {timeout:60000}, async t => {
  const { evaluate:e, capture, resize, send } = await componentBrowser(t,harness,1180)
  const text = () => e('document.body.innerText')
  const press = label => e('ui.press('+JSON.stringify(label)+')')
  const keyword = (value,index=0) => e('ui.type(\'[data-rule-keyword="'+index+'"]\','+JSON.stringify(value)+')')
  const row = (action,index=0) => e('ui.hit(\'[data-rule-'+action+'="'+index+'"]\')')
  const saved = () => e('ui.waitFor(() => !ui.one("[data-rule-keyword]"))')

  async function pick(name,query=name) {
    await e('ui.one("input[role=combobox]").select()')
    await send('Input.insertText',{text:query})
    const point = await e(`(async()=>{
      const item = await ui.waitFor(()=>[...document.querySelectorAll('[role=option]')].find(el=>el.innerText.includes(${JSON.stringify(name)})))
      await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))
      const rect = item.getBoundingClientRect()
      return {x:rect.x+rect.width/2, y:rect.y+rect.height/2}
    })()`)
    assert.ok(await e('ui.button("保存规则").disabled'), 'An unfinished category search must not reuse the prior selection')
    for (const type of ['mouseMoved','mousePressed','mouseReleased']) {
      await send('Input.dispatchMouseEvent',{type,...point,button:'left',clickCount:1})
    }
    await e('ui.waitFor(()=>!document.querySelector("[data-slot=combobox-content]"))')
  }

  await t.test('Review can limit a duplicate to this transaction, including paused and future rules', async () => {
    for (const [duplicate,message] of [
      [{disabled_duplicate:true},/停用/], [{future_duplicate:'2026-10'},/2026-10/],
      [{conflicting_account:'Expenses:Food'},/其他类别/], [{pending_duplicate:true},/另一笔/], [{},/已存在/],
    ]) {
      await e('ui.open("review")')
      await e('window.duplicate='+JSON.stringify(duplicate)+';ui.type("input:not([type=checkbox])","山间书店")')
      await e("ui.waitFor(() => !!ui.one('[data-rule-preview] [role=alert]'))")
      assert.match(await text(),message)
      assert.doesNotMatch(await text(),/本月预计改变类别/)
      assert.deepEqual(await e('preview'),{keywords:['山间书店'],account:'Expenses:Books',exclude_id:'payment'})
      assert.equal(await e('ui.one("main").dataset.blocked'),'true')
      await press('仅分类本笔')
      assert.equal(await e('ui.one("input[type=checkbox]").checked'),false)
      assert.equal(await e('!!ui.one("[data-rule-preview]")'),false)
      assert.equal(await e('ui.one("main").dataset.blocked'),'false')
      assert.deepEqual(await e('writes'),[])
    }
  })

  await t.test('New rules need only a keyword and a category', async () => {
    await e('ui.open()')
    await capture('rules-empty')
    await press('新增规则')
    assert.ok(await e('ui.button("保存规则").disabled'))
    assert.doesNotMatch(await text(), /生效月份|优先级|自始生效/)
    await keyword('山间书店')
    await pick('书籍')
    await capture('rules-create')
    await press('保存规则')
    await saved()
    assert.deepEqual(await e('writes'), [{method:'POST',path:'/api/rules',data:{keyword:'山间书店',account:'Expenses:Books',rev:'r1'}}])
    assert.match(await text(), /山间书店/)
    assert.doesNotMatch(await text(), /优先级|自始生效/)
    await capture('rules-list')
  })

  await t.test('Edit keywords and category, change direction, pause and resume', async () => {
    await e('ui.open("existing")')
    await row('edit')
    assert.equal(await e('ui.one("[data-rule-keyword]").value'),'山间书店')
    await keyword('Bookshop')
    await press('添加关键词')
    await keyword('Bookshop',1)
    assert.ok(await e('ui.button("保存规则").disabled'))
    assert.match(await text(),/关键词重复/)
    await keyword('Publisher',1)
    await pick('Author royalties')
    await press('保存规则')
    await saved()
    assert.deepEqual(await e('writes[0]'),{method:'PATCH',path:'/api/rules/0',
      data:{keywords:['Bookshop','Publisher'],account:'Income:Royalties',rev:'r1'}})
    assert.match(await e('ui.one(\'[data-rule-column="category"]\').innerText'),/收入.*Author royalties/s)
    await row('toggle')
    assert.equal(await e('ui.one("[data-rule-toggle]").textContent.trim()'),'启用')
    await row('toggle')
    assert.deepEqual(await e('writes.slice(1).map(w=>w.data)'),[{enabled:false,rev:'r2'},{enabled:true,rev:'r3'}])
  })

  await t.test('A disabled duplicate requires an explicit choice to enable it', async () => {
    await e('ui.open("paused")')
    await press('新增规则')
    await keyword('山间书店')
    await pick('书籍')
    await press('保存规则')
    assert.match(await e('ui.one("[role=alert]").innerText'),/书籍.*停用/)
    await capture('rules-duplicate')
    await press('查看已有规则')
    await saved()
    await e('ui.waitFor(() => document.activeElement.matches("[data-rule-edit]"))')
    assert.equal(await e('writes.length'),1)
    assert.equal(await e('ui.list().rules[0].enabled'),false)
    await row('toggle')
    assert.deepEqual(await e('writes[1].data'),{enabled:true,rev:'r1'})
  })

  await t.test('Legacy restrictions are visible and edits do not reset them', async () => {
    await e('ui.open("legacy")')
    await row('edit')
    await keyword('山间新书店')
    assert.match(await e('ui.one("[role=dialog]").innerText'),/2026-10/)
    assert.match(await e('ui.one("[role=dialog]").innerText'),/停用/)
    await pick('书籍','书')
    await capture('rules-legacy')
    await press('保存规则')
    await saved()
    assert.deepEqual(await e('writes[0].data'),{keywords:['山间新书店'],account:'Expenses:Books',rev:'r1'})
    assert.match(await text(),/2026-10/)
    assert.match(await text(),/已停用/)
  })

  await t.test('An active duplicate opens its existing row on another page', async () => {
    await e('ui.open("many")')
    await press('新增规则')
    await keyword('山间书店')
    await pick('书籍')
    await press('保存规则')
    await press('查看已有规则')
    await saved()
    await e('ui.waitFor(() => document.activeElement.dataset.ruleEdit==="20")')
    assert.equal(await e('writes.length'),1)
  })

  await t.test('Stale edits reload the latest row without overwriting it', async () => {
    await e('ui.open("existing")')
    await row('edit')
    await keyword('本地编辑')
    await e('ui.stale()')
    await press('保存规则')
    await saved()
    assert.match(await text(),/规则已变更/)
    assert.match(await text(),/别处更新/)
    assert.doesNotMatch(await text(),/本地编辑/)
    assert.equal(await e('writes.length'),1)
    await capture('rules-stale')
  })

  await t.test('Narrow English layout allows cancelling, then confirming removal', async () => {
    await resize(360)
    await e('ui.open("existing","en")')
    await row('edit')
    await keyword('Bookshop'.repeat(10))
    assert.ok(await e('document.querySelector("[role=dialog]").scrollWidth <= document.querySelector("[role=dialog]").clientWidth'))
    await capture('rules-edit-narrow')
    await press('Save rule')
    await saved()
    await row('delete')
    await press('Cancel')
    assert.equal(await e('writes.length'),1)
    await row('delete')
    assert.ok(await e('document.documentElement.scrollWidth<=innerWidth'))
    await capture('rules-remove-narrow')
    await press('Confirm removal')
    assert.deepEqual(await e('writes[1]'),{method:'DELETE',path:'/api/rules/0?rev=r2',data:{}})
    assert.equal(await e('document.querySelectorAll("[data-rule-index]").length'),0)
  })
})
