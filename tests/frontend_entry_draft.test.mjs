import assert from 'node:assert/strict'
import { test } from 'node:test'
import { componentBrowser } from './frontend_component_runner.mjs'

const harness = String.raw`
import React from 'react'
import { createRoot } from 'react-dom/client'
import { AppearanceProvider } from '/src/i18n.tsx'
import { NewEntryButton } from '/src/components/EntryDialog.tsx'
import '/src/styles/theme.css'

localStorage.setItem('ledger.appearance', JSON.stringify({locale:'en',theme:'light'}))
window.fetch = async path => {
  if (path === '/api/accounts') return Response.json({ groups:[] })
  if (!path.startsWith('/api/corrections/options?')) throw Error('Unexpected request: ' + path)
  const params = new URL(path, location.href).searchParams
  return Response.json({ capabilities:{}, manual_options:{
    kind:params.get('kind'), kinds:['expense','income','transfer'].map(value => ({value,label:value})),
    currency:params.get('currency') || 'CNY', currencies:['CNY','HKD'],
    source_accounts:[], target_accounts:[], categories:[], ledger_accounts:[],
    validation_issues:[], required_fields:[],
  } })
}
createRoot(document.querySelector('#root')).render(<AppearanceProvider><NewEntryButton onDone={()=>{}}/></AppearanceProvider>)

const field = name => [...document.querySelectorAll('label')].find(el => el.firstElementChild?.textContent === name)
async function waitFor(read) {
  for (let i=0; i<120; i++) {
    const result = read()
    if (result) return result
    await new Promise(requestAnimationFrame)
  }
  throw Error('Missing ' + read + ' in ' + document.body.innerText)
}
const click = async text => (await waitFor(() => [...document.querySelectorAll('button,[role=radio],[role=option]')]
  .find(el => el.textContent.trim() === text && !el.disabled))).click()
async function draft(payee, values) {
  await waitFor(() => field(payee) && field('Currency')?.querySelector('[role=combobox]:not(:disabled)'))
  const inputs = ['Amount',payee,'Memo'].map(name => field(name).querySelector('input'))
  if (values) inputs.forEach((input,i) => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,values[i])
    input.dispatchEvent(new InputEvent('input',{bubbles:true}))
  })
  return [...inputs.map(input => input.value),field('Currency').querySelector('[data-slot=select-value]').textContent.trim()]
}
window.ui = {click,draft,field}
`

test('manual and counterparty entries share the latest draft in both directions', async t => {
  const { evaluate:e, send, resize } = await componentBrowser(t,harness)
  async function selectCurrency(code) {
    await e("ui.field('Currency').querySelector('[role=combobox]').focus()")
    for (const type of ['keyDown','keyUp'])
      await send('Input.dispatchKeyEvent', {type, key:'ArrowDown', code:'ArrowDown', windowsVirtualKeyCode:40})
    await e('ui.click(' + JSON.stringify(code) + ')')
  }
  await e("ui.click('Add transaction')")
  await e("ui.draft('Merchant or counterparty')")
  await selectCurrency('HKD')
  const expense = await e("ui.draft('Merchant or counterparty',['500.00','Alex','Dinner'])")
  assert.deepEqual(expense, ['500.00','Alex','Dinner','HKD'])
  await e("ui.click('Counterparty')")
  assert.deepEqual(await e("ui.draft('Payee')"), expense)
  await selectCurrency('CNY')
  const updated = await e("ui.draft('Payee',['120.50','Sam','Lunch'])")
  assert.deepEqual(updated, ['120.50','Sam','Lunch','CNY'])
  await e("ui.click('Income')")
  assert.deepEqual(await e("ui.draft('Merchant or counterparty')"), updated)
  await resize(390)
  await e("ui.click('Counterparty')")
  assert.deepEqual(await e("ui.draft('Payee')"), updated)
  assert.ok(await e('document.querySelector("[role=dialog]").scrollWidth <= document.querySelector("[role=dialog]").clientWidth'))
  await e("ui.draft('Payee',['','',''])")
  await e("ui.click('Internal transfer')")
  assert.deepEqual(await e("ui.draft('Merchant or counterparty')"),['','','','CNY'])
})
