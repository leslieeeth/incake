import { manualKindLabel } from '../lib/ledgerLanguage'
import { useI18n } from "../i18n"
import { formatSourceAmount } from '../lib/presentation/amount'

import { useEffect, useRef, useState } from 'react'
import type { VoucherRef } from '../api/contracts/voucherReference'
import { readContext } from '../api/readCache'

import { ReadNotice } from './ReadNotice'
import { AddAccount } from './setup/AddAccount'
import { isReadyAccountInitialization } from '../api/initialization'
import { accountsApi } from '../api/accounts'
import { entryAttempt, EntryUnconfirmed, submitEntry, pendingAttempt, rememberAttempt, type EntryAttempt } from '../api/entries'
import { blankDoubleEntry, DoubleEntryFields, useDoubleEntryOptions } from './DoubleEntryFields'
import { ChoiceGroup } from './ChoiceGroup'
import { ApiError } from '../api/errors'
import { Banner } from './layout/Banner'
import {
  ENTRY_FIELD_CN,
} from '../api/labels'
import type {
  CreateEntryInput, EntryBadRequest,
  EntryConflict, EntryKind, EntryOption, EntryWriteResult, FeedRow,
} from '../api/types'
import { formErrorAttrs, enterSubmits, useScrollToFirstError } from '../lib/form'
import { isApprovedPurpose } from './ApprovedPurpose'
import { toast } from '../lib/notifications'
import { TOAST_SHORT } from '../lib/toast'
import { ManualTransactionControls, useManualTransactionOptions } from './ManualTransactionFields'
import { corrections, voucherIdentityPath } from '../api/corrections'
import { useRead } from '../api/useRead'
import { useCorrectionIntent, correctionRequired } from '../hooks/useCorrectionIntent'
import { goCorrection } from '../lib/correctionUi'
import { VoucherButton } from './corrections/VoucherDetails'
import { Button } from './ui/button'

import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader,
  DialogTitle,
} from './ui/dialog'

interface Failure {

  detail: string

  field?: string

  options?: EntryOption[]

  reason?: 'conflict' | 'busy'

  latestVersion?: string
  latestEntry?: unknown
}

function toFailure(e: ApiError): Failure {
  if (e.status === 400) {
    const b = (e.body ?? {}) as EntryBadRequest
    return { detail: e.detail, field: b.field, options: b.options }
  }
  if (e.status === 409) {
    const b = (e.body ?? {}) as EntryConflict
    if (b.reason === 'conflict') {
      return {
        detail: e.detail,
        reason: 'conflict',
        latestVersion: b.version,
        latestEntry: b.entry,
      }
    }

    return { detail: e.detail, reason: 'busy' }
  }
  return { detail: e.detail }
}

function closedMonths(r: EntryWriteResult): string[] | null {
  if (!r.closed_month && !r.needs_reclose && !r.closed_months) return null
  return r.closed_months?.length ? r.closed_months : r.month ? [r.month] : []
}

function ClosedMonthDone({ months, onClose }: { months: string[]; onClose: () => void }) {
  const { t: uiText } = useI18n()
  return <div className="flex flex-col items-start gap-3">
    <Banner tone="ok">{uiText("已保存。", "Saved.")}{months.length > 0 && <div className="mt-1 text-min tnum">
      {uiText("涉及月份", "Months affected")} {months.join('、')}
    </div>}</Banner>
    <Button size="sm" onClick={onClose}>{uiText("知道了", "Got it")}</Button>
  </div>
}

function Alert({ tone, children }: {
  tone: 'warn' | 'bad'; children: React.ReactNode
}) {
  return (
    <Banner tone={tone} {...formErrorAttrs}>
      {children}
    </Banner>
  )
}

function FailureBanner({ f, onRefresh }: {
  f: Failure; onRefresh: () => void
}) {
  const { t: uiText } = useI18n()
  if (f.reason === 'conflict') {
    return (
      <Alert tone="bad">
        <div>{f.detail}</div>
        <div className="mt-2 text-min">
          {uiText("当前版本", "Current version")} <span className="tnum">{f.latestVersion ?? '—'}</span>
        </div>
        <LatestEntry entry={f.latestEntry} />
        <Button size="sm" variant="outline" className="mt-2" onClick={onRefresh}>
          {uiText("取最新的这一笔", "Load latest entry")}
        </Button>
      </Alert>
    )
  }
  if (f.reason === 'busy') {
    return <Alert tone="warn">{f.detail}</Alert>
  }
  return <Alert tone="bad">{f.detail}</Alert>
}

function LatestEntry({ entry }: { entry: unknown }) {
  if (!entry || typeof entry !== 'object') return null
  const rows = Object.entries(entry as Record<string, unknown>).filter(([key, value]) =>
    ['date', 'amount', 'currency', 'payee', 'note'].includes(key) && (typeof value === 'string' || typeof value === 'number'))
  if (!rows.length) return null
  return (
    <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-min">
      {rows.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="text-ink-3">{ENTRY_FIELD_CN[k]}</dt>
          <dd className="m-0 break-words text-ink">{String(v)}</dd>
        </div>
      ))}
    </dl>
  )
}

const today = () => {
  const d = new Date()
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`
}

const blank = () => ({
  kind: 'expense' as EntryKind,
  date: today(),
  accountId: '', subAccount: '',
  currency: '',
  toAccountId: '', toSubAccount: '',
  amount: '', category: '', prepaid: null as CreateEntryInput['prepaid'], note: '', payee: '',
})

function FundingAccountGuidance({ needed }: { needed: boolean }) {
  const { t } = useI18n()
  // An unconfirmed save needs the same request ID even after the user closes the registration dialog.
  const [adding, setAdding] = useState(false)
  const active = needed || adding
  const setup = useRead(active ? '/api/setup?view=accounts' : null, accountsApi.accountSetup)
  const catalog = useRead(active ? '/api/catalog' : null, accountsApi.catalog)
  if (!active) return null
  if (!adding && setup.error) return <ReadNotice error={setup.error} retry={setup.retry}/>
  if (!adding && catalog.error) return <ReadNotice error={catalog.error} retry={catalog.retry}/>
  const state = setup.data
  return <Banner tone="mut" className="flex flex-wrap items-center gap-2">
    {needed && <span role="status" className="min-w-0 flex-1 basis-56">{t('暂无可用资金账户，请核对日期或添加账户。现金请到「账户 → 科目登记」添加。',
      'No funding account available. Check the date or add an account. For cash, go to Accounts → Register accounts.')}</span>}
    {state && isReadyAccountInitialization(state.initialization) && catalog.data &&
      <AddAccount st={state} cat={catalog.data.channels} allowBookingLink={false} onRegistrationActive={setAdding} onAdded={setup.retry}/>}
  </Banner>
}

export function NewEntryButton({ onDone }: { onDone: () => void }) {
  const { t: uiText } = useI18n()
  const [open, setOpen] = useState(false)
  const [receipt, setReceipt] = useState<{ reference: VoucherRef; ledger: number } | null>(null)
  return (
    <div className="flex flex-wrap items-center gap-2">
      {receipt?.ledger === readContext() && <VoucherButton reference={receipt.reference} label={uiText("查看凭证", "View journal entry")} onChanged={() => setReceipt(null)}/>}
      <Button onClick={() => { setReceipt(null); setOpen(true) }}>{uiText("记一笔", "Add transaction")}</Button>
      <NewEntryDialog open={open} onOpenChange={setOpen} onDone={onDone} onPosted={setReceipt} />
    </div>
  )
}

function NewEntryDialog({ open, onOpenChange, onDone, onPosted }: {
  open: boolean; onOpenChange: (v: boolean) => void; onDone: () => void
  onPosted: (receipt: { reference: VoucherRef; ledger: number }) => void
}) {
  const { t: uiText, locale } = useI18n()
  const vocabulary = useRead(open ? '/api/accounts' : null, accountsApi.accounts)
  const [f, setF] = useState(blank)
  const [optionsReady, setOptionsReady] = useState(false)
  const [isDouble, setIsDouble] = useState(false)
  const [double, setDouble] = useState(() => blankDoubleEntry(today()))
  const [doubleReady, setDoubleReady] = useState(false)
  const [fail, setFail] = useState<Failure | null>(null)
  const [busy, setBusy] = useState(false)
  const saving = useRef(false)
  const [pending, setPending] = useState<EntryAttempt | null>(null)
  const [changedReceipt, setChangedReceipt] = useState(false)

  const [done, setDone] = useState<string[] | null>(null)
  const body = useScrollToFirstError(fail)
  const saveCorrection = useCorrectionIntent()
  const entryValue: CreateEntryInput = { kind: f.kind, date: f.date, account_id: f.accountId,
    sub_account: f.subAccount, amount: f.amount, currency: f.currency, category: f.category,
    prepaid: f.prepaid, to_account_id: f.toAccountId, to_sub_account: f.toSubAccount, payee: f.payee, note: f.note }
  const disposition = useManualTransactionOptions(entryValue, undefined, undefined, open)
  const doubleOptions = useDoubleEntryOptions(double, open && isDouble)

  useEffect(() => {
    if (open) {
      const attempt = pendingAttempt()
      setPending(attempt); setFail(null); setDone(null); setChangedReceipt(false)
      if (attempt) {
        const value = attempt.payload
        if (value.kind === 'double_entry') {
          setIsDouble(true); setDouble(value); setDoubleReady(false)
        } else {
          setIsDouble(false)
          setF({kind:value.kind, date:value.date, amount:value.amount, currency:value.currency ?? '',
            accountId:value.account_id, subAccount:value.sub_account ?? '', category:value.category ?? '',
            toAccountId:value.to_account_id ?? '', toSubAccount:value.to_sub_account ?? '',
            payee:value.payee ?? '', note:value.note ?? '', prepaid:value.prepaid ?? null})
        }
        return
      }
      setF(blank())
      setIsDouble(false); setDouble(blankDoubleEntry(today())); setDoubleReady(false)
    }
  }, [open])

  const prepaid = f.kind === 'expense' ? f.prepaid : null
  const needCat = f.kind !== 'transfer' && !prepaid
  const legacyReady = !!f.date && !!f.accountId && !!f.amount.trim()
    && (!needCat || !!f.category)
    && (f.kind !== 'transfer' || !!f.toAccountId)
    && Boolean(disposition.data) && !disposition.busy && !disposition.error && optionsReady

  const ready = pending ? !changedReceipt && pending.ledger === readContext() : isDouble ? doubleReady && Boolean(double.preview_token) : legacyReady
  const intoClosed = !pending && (isDouble ? doubleOptions.data : disposition.data)?.capabilities.manual_create_mode === 'correction'

  const submit = () => {
    const ledger = readContext()
    if (saving.current || (pending && pending.ledger !== ledger)) return
    saving.current = true
    const finish = () => { saving.current = false; setBusy(false) }
    setBusy(true)
    setFail(null)
    const ordinary: CreateEntryInput = {
      kind: f.kind,
      date: f.date,
      account_id: f.accountId,
      amount: f.amount.trim(),
      currency: f.currency,
    }
    if (f.subAccount) ordinary.sub_account = f.subAccount
    if (needCat && f.category) ordinary.category = f.category
    if (prepaid) ordinary.prepaid = prepaid
    if (f.kind === 'transfer') {
      ordinary.to_account_id = f.toAccountId
      if (f.toSubAccount) ordinary.to_sub_account = f.toSubAccount
    }
    if (f.note.trim()) ordinary.note = f.note.trim()
    if (f.payee.trim()) ordinary.payee = f.payee.trim()
    const p = pending?.payload ?? (isDouble ? double : ordinary)
    const toDraft = async () => {
      const result = await saveCorrection({ type: 'manual_create', entry: p })
      onOpenChange(false); goCorrection(result.id)
    }
    if (intoClosed) {
      void toDraft().catch((e: ApiError) => setFail(toFailure(e))).finally(finish)
      return
    }

    const attempt = pending ?? entryAttempt(p)
    rememberAttempt(attempt)
    const clearAttempt = () => {
      if (pendingAttempt()?.key === attempt.key) rememberAttempt(null)
      setPending(null)
    }
    submitEntry(attempt, Boolean(pending))
      .then((r) => {
        if (ledger !== readContext()) return
        clearAttempt()
        toast.add({ type: 'success', timeout: TOAST_SHORT, title: uiText('记好了', 'Entry saved'),
                    description: `${p.date}　${formatSourceAmount(p.amount, p.currency)} ${p.currency}` })
        const c = closedMonths(r)
        if (c) setDone(c)
        else {
          const reference = r.voucher_ref
          if (r.id && r.version && reference?.entry_id === r.id
              && reference.month === r.month && reference.source === 'manual' && reference.stage === 'posted'
              && !reference.archive && reference.content_revision) onPosted({ reference, ledger })
          onDone(); onOpenChange(false)
        }
      })
      .catch(async (e: ApiError) => {
        if (ledger !== readContext()) return
        const code = (e.body as {code?:string} | null)?.code
        if (code === 'entry_receipt_stale' || code === 'conflict') {
          setChangedReceipt(true)
          setPending(attempt)
          return
        }
        if (e instanceof EntryUnconfirmed || code === 'workspace_changed') {
          setPending(attempt)
          return
        }
        clearAttempt()
        if (correctionRequired(e)) { try { await toDraft() } catch (failure) { setFail(toFailure(failure as ApiError)) } }
        else {
          if (isDouble) {
            const { preview_token: _token, ...unconfirmed } = double
            setDouble(unconfirmed)
          }
          setFail(toFailure(e))
        }
      })
      .finally(finish)
  }

  const go = () => { if (ready && !busy) submit() }

  return (
    <Dialog open={open} onOpenChange={(v) => { if (!busy) onOpenChange(v) }}>
      <DialogContent showCloseButton={!busy} className={'max-h-[calc(100%-2rem)] grid-cols-[minmax(0,1fr)] grid-rows-[auto_minmax(0,1fr)_auto] overflow-y-auto overscroll-contain '+(isDouble ? 'sm:max-w-2xl' : 'sm:max-w-lg')}>
        <DialogHeader>
          <DialogTitle>{uiText("记一笔", "Add transaction")}</DialogTitle>
          {intoClosed && <DialogDescription>{uiText("本月已结账。", "This month is closed.")}</DialogDescription>}
        </DialogHeader>

        <form {...enterSubmits(go, !ready || busy || !!done)}
              className="contents">

        {done ? (
          <ClosedMonthDone months={done}
                           onClose={() => { onOpenChange(false); onDone() }} />
        ) : pending ? (
          <Alert tone="warn">
            {changedReceipt ? uiText('原凭证已变更，请核对流水。','The original entry changed. Check transactions.') :
              uiText('结果待核实', 'Unconfirmed')}
            {pending.ledger === readContext() && <div className="mt-1 flex flex-wrap gap-x-3 tnum">
              <time>{pending.payload.date}</time>
              <span>{formatSourceAmount(pending.payload.amount, pending.payload.currency)} {pending.payload.currency}</span>
            </div>}
          </Alert>
        ) : (
        <div ref={body}
             className="flex min-h-0 min-w-0 max-h-[62vh] flex-col gap-3.5 overflow-x-hidden overflow-y-auto scrollbar-thin pr-0.5">
          {vocabulary.error && <Alert tone="bad">{vocabulary.error}</Alert>}
          {fail && (isDouble || fail.reason || !fail.field)
            && <FailureBanner f={fail} onRefresh={onDone} />}

          <FundingAccountGuidance needed={!isDouble && !busy && !disposition.busy && !disposition.error &&
            disposition.data?.manual_options?.source_accounts.some(row => row.allowed) === false}/>
          {isDouble ? <>
            <div inert={busy}><ChoiceGroup wrap={locale === 'en' ? 'twoColumns' : false} label={uiText("记账类型", "Transaction type")} value="double_entry" options={[
              ...(disposition.data?.manual_options?.kinds ?? []).filter(kind => kind.value !== 'double_entry')
                .map(kind => ({ ...kind, label: manualKindLabel(kind.value, kind.label, uiText) })),
              { value: 'double_entry', label: uiText('往来', 'Counterparty') },
            ]} onChange={kind => {
              if (kind === 'double_entry') return
              setF({ ...f, kind: kind as EntryKind, date: double.date, category: '', prepaid: null, toAccountId: '', toSubAccount: '' })
              setIsDouble(false); setDoubleReady(false); setFail(null)
            }}/></div>
            <DoubleEntryFields value={double} optionsRead={doubleOptions} disabled={busy} onReadyChange={setDoubleReady}
              onChange={value => { setDouble(value); setFail(null) }}/>
          </> : <ManualTransactionControls value={entryValue} optionsRead={disposition} noteLabel="摘要"
            onSelectDoubleEntry={() => { setDouble(blankDoubleEntry(f.date)); setIsDouble(true); setDoubleReady(false); setFail(null) }}
            vocab={vocabulary.data?.vocab} disabled={busy} onReadyChange={setOptionsReady}
            failure={fail && !fail.reason ? fail : undefined} onCreated={vocabulary.retry}
            onChange={value => setF({ kind: value.kind, date: value.date, accountId: value.account_id, subAccount: value.sub_account ?? '',
              amount: value.amount, currency: value.currency ?? '', category: value.category ?? '', prepaid: value.prepaid ?? null,
              toAccountId: value.to_account_id ?? '', toSubAccount: value.to_sub_account ?? '', payee: value.payee ?? '', note: value.note ?? '' })}/> }

        </div>
        )}

        {!done && (
          <DialogFooter>
            <Button variant="outline" disabled={busy}
                    onClick={() => onOpenChange(false)}>{pending ? uiText('稍后核对', 'Check later') : uiText("取消", "Cancel")}</Button>
            {changedReceipt ? <Button type="button" onClick={() => {
              rememberAttempt(null); setPending(null); onOpenChange(false); onDone()
            }}>{uiText('返回流水核对', 'Review transactions')}</Button> :
            <Button type="submit" disabled={!ready} loading={busy}>
              {pending ? uiText('核对并重试', 'Review and retry') : intoClosed ? uiText("保存更正草稿", "Save correction draft") : !isDouble && prepaid ? uiText("确认按月分摊", "Save monthly allocation") : uiText("记这一笔", "Save transaction")}
            </Button>}
          </DialogFooter>
        )}

        </form>
      </DialogContent>
    </Dialog>
  )
}

export function EditEntryButton({ row, onDone }: { row: FeedRow; onDone: () => void }) {
  const { t: uiText } = useI18n()
  const protectedNote = isApprovedPurpose(row) || row.is_noncash === true
  if (protectedNote && !(row.editable && row.editable_fields.includes('note') && row.allowed_actions?.includes('edit_note'))) return null
  if (!row.voucher_ref && !row.id) return null
  return <VoucherButton reference={row.voucher_ref ?? undefined} entryId={row.id ?? undefined}
    month={row.ym} source={row.source} edit label={uiText("调整该笔凭证", "Edit journal entry")} onChanged={onDone}/>
}

export function LegacyManualVoidButton({ row, onDone }: {
  row: FeedRow; onDone: () => void
}) {
  const { t: uiText } = useI18n()
  const hint = { month: row.ym, source: row.source }
  const path = row.id ? voucherIdentityPath(row.id, hint) : null
  const read = useRead(path, () => corrections.voucherByEntry(row.id!, hint))
  const data = read.data, current = data?.current_ref, capabilities = data?.capabilities
  if (read.busy || read.error || !data || data.as_issued !== null || data.current_changes?.length !== 0
      || !current || current.archive !== null || !current.content_revision || !current.locator || current.locator !== data.voucher_ref?.locator
      || current.entry_id !== row.id || current.month !== row.ym || current.source !== row.source
      || (capabilities?.save_mode !== 'direct' && capabilities?.save_mode !== 'correction')
      || !Array.isArray(capabilities.actions) || !capabilities.actions.includes('manual_void')) return null
  return <VoucherButton reference={current} edit action="manual_void" label={uiText("撤销记录", "Void entry")} onChanged={onDone}/>
}

export function WhyNoDelete() {
  const { t: uiText } = useI18n()
  return (
    <p className="m-0 text-tiny text-ink-3">
      {uiText("保留原账单。更正方式见凭证详情。", "Original statement kept. See entry details for corrections.")}
    </p>
  )
}
