import { useI18n } from "../../i18n"
import {SetupAlert as Alert} from './SetupFeedback'
import { useEffect, useRef, useState, useSyncExternalStore } from 'react'

import { policyApi } from '../../api/policyAssets'
import { accountsApi } from '../../api/accounts'
import { ApiError } from '../../api/errors'

import { setupAccountsCn } from '../../api/labels'
import type { CatalogChannel, CreateSetupAssetInput, SetupState } from '../../api/types'

import { AccountSelect } from '../AccountSelect'

import { Button } from '../ui/button'
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader,
  DialogTitle, DialogTrigger,
} from '../ui/dialog'
import { Input } from '../ui/input'
import { DateInput } from '../DateInput'
import { availableInstitutions, InstitutionPicker } from './InstitutionPicker'
import { useOtherAccount, managedReady, ManagedAccountFields, useRegistration } from './ManagedAccountFields'

import { readContext, subscribeReads } from '../../api/readCache'
import { AccountBanks, useLocalDirectory, type BankPosition } from './AccountBanks'
import { FirstStatement } from './FirstStatement'
import type { Trial } from './TrialLayout'
import { enterSubmits } from '../../lib/form'

import { toast } from '../../lib/notifications'
import { TOAST_LONG, TOAST_SHORT, toastUnexpectedFailure } from '../../lib/toast'
import { BASE, navigate } from '../../router'
import { localDate } from '../../lib/datePeriod'

import {payloadOf,instanceNeeds,validFunding,fieldLabel} from './instanceModel'

type AddAccountProps = {
  allowBookingLink?: boolean
  onRegistrationActive?: (active: boolean) => void
  cat: CatalogChannel[]; st: Pick<SetupState, 'assets' | 'revision' | 'funding_accounts' | 'managed_accounts'>; onAdded: () => void
}
export function AddAccount(props:AddAccountProps) {
  const context=useSyncExternalStore(subscribeReads,readContext)
  return <AddDialog key={context} {...props}/>
}
function AddDialog({cat,st,onAdded,allowBookingLink=true,onRegistrationActive}:AddAccountProps) {
  const [trial,setTrial]=useState<Trial>()
  const [pdf,setPdf]=useState(false)
  const position=useRef<BankPosition>({query:''})
  const { t: uiText } = useI18n()
  const [open, setOpen] = useState(false)
  const [mounted, setMounted] = useState(false)
  const [pick, setPick] = useState<string>('')
  const [fields, setFields] = useState<Record<string, string>>(() => ({ opened_on: localDate() }))
  const [busy, setBusy] = useState(false)
  const [err, setErr] = useState<string | null>(null)
  const attempts = useRef(new Map<string, CreateSetupAssetInput>())

  const other = useOtherAccount(localDate())
  const { manual, setManual } = other
  const capability = st.managed_accounts
  const options = availableInstitutions(cat, st.assets)
  const chosen = options.find((o) => o.key === pick)

  const needs = chosen ? instanceNeeds(chosen.channel).filter((n) => !n.secret) : []

  const acceptsFunding = needs.some(field => field.key === 'funding_account_id')
  const missing = needs.some((n) => !n.optional && !(fields[n.key] ?? '').trim())
    || !fields.opened_on
    || chosen?.channel.instance_mode === 'multiple' && !st.revision
    || acceptsFunding && !validFunding(st.funding_accounts, fields.funding_account_id ?? '', fields.funding_sub_account ?? '')

  const reset = () => {
    setPdf(false);setTrial(undefined); position.current={query:''}
    setPick(''); setFields({ opened_on: localDate() }); setErr(null)
    attempts.current.clear(); other.reset()
  }
  const registration = useRegistration(() => {
    toast.add({ type: 'success', timeout: TOAST_SHORT, title: uiText('账户已添加', 'Account added') })
    setOpen(false); onAdded()
  })
  useEffect(() => {
    onRegistrationActive?.(open || registration.uncertain)
  }, [open, registration.uncertain, onRegistrationActive])
  const saving = busy || registration.busy
  const canRegister = capability?.rev && capability.currencies.length && capability.products.length
  const directory=useLocalDirectory(!!(mounted&&canRegister))
  const unified=!!(mounted&&canRegister&&!directory.failed&&(!directory.catalog||directory.catalog.formats.length))
  const banks=unified&&!chosen&&!manual&&!trial
  const blocked = saving || (manual
    ? !registration.uncertain && (!canRegister || !managedReady(manual, capability))
    : !chosen || missing)
  const close = () => {
    setOpen(false)
  }
  const submit = () => {
    if (blocked) return
    if (manual) {
      if (manual.product && capability) void registration.submit({
        ...manual, product: manual.product, name: manual.name.trim(),
        opening_balance: manual.opening_balance?.trim() || null, rev: capability.rev,
      })
      return
    }
    if (!chosen) return
    setBusy(true)
    setErr(null)
    if (chosen.channel.instance_mode === 'multiple') {
      const label = (fields.label ?? '').trim()
      const intent = { channel: chosen.channel.id, opened_on: fields.opened_on!, ...(label ? { label } : {}),
        ...(acceptsFunding && fields.funding_account_id ? { funding_account_id: fields.funding_account_id,
          ...(fields.funding_sub_account ? { funding_sub_account: fields.funding_sub_account } : {}) } : {}) }
      const key = JSON.stringify(intent)
      let request = attempts.current.get(key)
      if (!request) {
        request = { ...intent, revision: st.revision, idempotency_key: crypto.randomUUID() }
        attempts.current.set(key, request)
      }
      void policyApi.createSetupAsset(request).then(reply => {
        if (reply.created !== true || !reply.asset.account_id || reply.accounts?.mode === 'snippet') {
          setErr('账户创建结果不完整，请刷新后核对。'); return
        }
        toast.add({ type: 'success', timeout: TOAST_SHORT, title: uiText('账户已添加', 'Account added') })
        setOpen(false); onAdded()
      }).catch((e: ApiError) => {

        if (e.status === 409) { attempts.current.delete(key); onAdded() }
        setErr(e.detail); toastUnexpectedFailure(e, '账户没添上')
      }).finally(() => setBusy(false))
      return
    }
    const one: Record<string, unknown> = { channel: chosen.channel.id }
    if (chosen.slot) one.slot = chosen.slot

    for (const n of needs) {
      const v = (fields[n.key] ?? '').trim()
      if (v || !n.optional) one[n.key] = v
    }
    const label = (fields.label ?? '').trim()
    if (label) one.label = label

    accountsApi.putSetup([...st.assets.map(payloadOf), one],
                 { createAccounts: true, openedOn: fields.opened_on! })
      .then((r) => {

        const snippet = r.accounts?.mode === 'snippet'
        toast.add({ type: snippet ? 'warning' : 'success',
                    timeout: snippet ? TOAST_LONG : TOAST_SHORT,
                    title: setupAccountsCn(r.accounts) })
        setOpen(false); onAdded()
      })
      .catch((e: ApiError) => {

        const b = (e.body ?? {}) as { saved?: boolean }
        if (b.saved) {
          toast.add({ type: 'warning', timeout: TOAST_LONG, title: e.detail })
          setOpen(false); onAdded()
        } else {
          setErr(e.detail)
        }
        toastUnexpectedFailure(e, '账户没添上')
      })
      .finally(() => setBusy(false))
  }

  const bookingLink = allowBookingLink && (
    <Button type="button" variant="link" size="sm" disabled={busy}
      className="h-auto max-w-full px-1 text-left whitespace-normal"
      onClick={() => { close(); navigate(BASE + '/booking') }}>
      {uiText("登记现金、借款或固定资产", "Register cash, loans or fixed assets")}
    </Button>
  )

  return (
    <>
      <Dialog open={open} onOpenChangeComplete={visible=>{
        if(!visible&&!open){
          setMounted(false)
          if(!registration.uncertain){reset();registration.clearError()}
        }
      }} onOpenChange={(value, event) => {
        if (!value && saving) { event.cancel(); return }
        if (value) {
          if(!registration.uncertain){reset();registration.clearError()}
          setMounted(true)
          setOpen(true)
        }
        else close()
      }}>
        <DialogTrigger render={<Button size="sm" variant="secondary" />}>
          {registration.uncertain ? uiText('核实账户登记', 'Verify account') : uiText('添加账户', 'Add account')}
        </DialogTrigger>
        <DialogContent showCloseButton={!saving} aria-describedby={undefined}
          className={'max-h-[calc(100%-2rem)] grid-cols-[minmax(0,1fr)] grid-rows-[auto_minmax(0,1fr)_auto] '+(canRegister
            ? 'h-[min(36rem,calc(100%-2rem))] sm:h-[min(33rem,calc(100%-2rem))] sm:max-w-2xl lg:max-w-3xl sm:p-6':'sm:max-w-md')}>
          {(trial || (chosen && pdf)) && capability && directory.catalog ? <FirstStatement key={trial?.format_id??chosen?.key}
            native={pdf?chosen:undefined} withoutFile={()=>setPdf(false)} item={trial} catalog={directory.catalog}
            options={capability} busy={saving} setBusy={setBusy}
            back={clear=>{if(clear)position.current={query:'',category:position.current.category};setTrial(undefined);setPdf(false);setPick('')}}
            saved={()=>{
              toast.add({type:'success',timeout:TOAST_SHORT,title:uiText('已添加账户并导入账单','Account added and statement imported')})
              setOpen(false);onAdded()
            }}/> : banks ? <>
            <DialogHeader className="pr-9"><DialogTitle>{uiText('添加账户','Add account')}</DialogTitle></DialogHeader>
            {directory.catalog?<AccountBanks position={position.current} native={options} installed={capability?.institutions??[]}
              catalog={directory.catalog} chooseLocal={setTrial} chooseInstalled={other.chooseFormat} manual={other.choose}
              choose={item=>{setPick(item.key);setPdf(['n26','boc','hsbc','za'].includes(item.channel.id)&&item.channel.kind==='file');setFields({opened_on:localDate()});setErr(null)}}/>
              :<p role="status">{uiText('正在读取…','Loading…')}</p>}
            {bookingLink && <div>{bookingLink}</div>}
          </> : <>
          <DialogHeader>
            <DialogTitle>{uiText("添加账户", "Add account")}</DialogTitle>
            <DialogDescription className="sr-only">{uiText("选择机构并填写账户信息", "Choose an institution and enter account details")}</DialogDescription>
          </DialogHeader>

          <form {...enterSubmits(submit, blocked)} className="contents">
          <div className="min-h-0 min-w-0 overflow-y-auto overscroll-contain px-1 py-1 scrollbar-thin" data-add-account-body>
          {manual && capability ? <div className="grid gap-3">
            <ManagedAccountFields value={manual} options={other.picked ? { ...capability, institutions: [other.picked] } : capability} opening
              disabled={saving || registration.uncertain}
              onChange={value => { setManual(value); registration.clearError() }}/>
            {registration.error && <Alert tone="bad">{registration.error}</Alert>}
          </div> : <>
            <div className="flex flex-col gap-3">
              {unified && chosen ? <div className="flex flex-wrap items-center gap-3">
                <Button type="button" variant="link" size="sm" className="px-0" disabled={saving}
                  onClick={()=>{setPick('');setFields({opened_on:localDate()});setErr(null)}}>{uiText('返回银行列表','Back to banks')}</Button>
                <strong className="wrap-anywhere">{uiText(chosen.name,chosen.channel.name_en||chosen.name)}</strong>
              </div> : <>
              {directory.failed&&<div role="alert" className="flex flex-wrap items-center gap-2 text-warn">
                {uiText('部分银行未能加载','Some banks could not be loaded')}
                <Button type="button" variant="link" size="sm" disabled={busy} onClick={directory.retry}>{uiText('重试','Retry')}</Button>
              </div>}
              <InstitutionPicker choices={options} selected={chosen} disabled={busy}
                onSelect={item => {
                  setPick(item?.key ?? '')
                  setFields(f => ({ opened_on: f.opened_on ?? localDate() }))
                  setErr(null)
                }}
                institutions={capability?.institutions} onFormat={canRegister ? other.chooseFormat : undefined}
                onOther={canRegister ? other.choose : undefined}/></>}
              {chosen && <label className="flex flex-col gap-1.5">
                <span className="text-min text-ink-3">{uiText("开始记账日期", "Start date")}</span>
                <DateInput label={uiText("开始记账日期", "Start date")} value={fields.opened_on ?? ''} disabled={busy}
                  onChange={date => setFields(f => ({ ...f, opened_on: date }))}/>
              </label>}

              {needs.map((n) => (
                <label key={n.key} className="flex flex-col gap-1.5">
                  <span className="text-min text-ink-3">{fieldLabel(n)}</span>
                  {n.key === 'funding_account_id' ? <AccountSelect fundingAccounts={st.funding_accounts ?? []} value={fields[n.key] ?? ''}
                    clearable placeholder={uiText("稍后设置", "Set up later")} disabled={busy}
                    subAccount={fields.funding_sub_account ?? ''}
                    onSubAccountChange={account => { setFields(f => ({ ...f, funding_sub_account: account })); setErr(null) }}
                    onChange={id => { setFields(f => ({ ...f, [n.key]: id, funding_sub_account: '' })); setErr(null) }}/>
                    : <Input autoComplete="off" disabled={busy} placeholder={n.placeholder ?? ''}
                         value={fields[n.key] ?? ''}
                         onChange={(e) => setFields(
                           (f) => ({ ...f, [n.key]: e.target.value }))} />}
                  {n.hint && <span className="text-tiny text-ink-3">{n.hint}</span>}
                </label>
              ))}

              {chosen && (
                <label className="flex flex-col gap-1.5">
                  <span className="text-min text-ink-3">{uiText("叫什么名字（选填）", "Display name (optional)")}</span>
                  <Input autoComplete="off" disabled={busy}
                         placeholder={chosen.name}
                         value={fields.label ?? ''}
                         onChange={(e) => setFields(
                           (f) => ({ ...f, label: e.target.value }))} />
                </label>
              )}

              {err && <Alert tone="bad">{err}</Alert>}
            </div>
            {!unified && bookingLink}
          </>}
          </div>
          <DialogFooter className="flex-row flex-wrap justify-end">
            {manual && !registration.uncertain && <Button type="button" variant="link" disabled={saving}
              onClick={() => { other.back(); registration.clearError() }}>{uiText('返回', 'Back')}</Button>}
            <Button type="button" variant="outline" disabled={saving} onClick={close}>
              {registration.uncertain ? uiText("关闭", "Close") : uiText("取消", "Cancel")}
            </Button>
            <Button type="submit" disabled={blocked} loading={saving}>
              {registration.uncertain ? uiText("重试", "Retry") : uiText("添加", "Add")}
            </Button>
          </DialogFooter>
          </form></>}
        </DialogContent>
      </Dialog>
    </>
  )
}
