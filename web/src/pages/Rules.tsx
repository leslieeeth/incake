import { useLayoutEffect, useRef, useState, useSyncExternalStore } from 'react'
import { Trash2 } from 'lucide-react'
import { accountsApi } from '../api/accounts'
import { ApiError, publicErrorMessage } from '../api/errors'
import { queueApi } from '../api/queue'
import { acceptRead, readContext, subscribeReads } from '../api/readCache'
import type { Rule, RuleConflictBody, RuleList } from '../api/types'
import { useRead } from '../api/useRead'
import { Pager, usePaged } from '../components/Pager'
import { ReadNotice } from '../components/ReadNotice'
import { RuleEditor, type RuleDraft } from '../components/RuleEditor'
import { Banner } from '../components/layout/Banner'
import { Section } from '../components/layout/Section'
import { Button } from '../components/ui/button'
import { Skeleton } from '../components/ui/skeleton'
import { common, useI18n } from '../i18n'

const RULE_COLUMNS = 'sm:grid-cols-[minmax(0,2fr)_minmax(0,1.2fr)_10rem]'
const RULE_TERM = 'mb-0.5 text-min text-ink-3 sm:sr-only'
type Selection = { rev: string } & ({ kind: 'edit'; rule?: Rule } | { kind: 'delete'; rule: Rule })
type ReturnFocus = { action: 'edit' | 'delete' | 'toggle'; index: number } | 'add' | 'notice'

function conflictList(body: unknown): RuleList | null {
  const r = (body as RuleConflictBody | null)?.rules
  return r && Array.isArray(r.rules) ? r : null
}

export function RulesPage() {
  const ledger = useSyncExternalStore(subscribeReads, readContext)
  return <LedgerRules key={ledger} />
}

function LedgerRules() {
  const { t, locale } = useI18n()
  const rules = useRead('/api/rules', queueApi.rules)
  const accounts = useRead('/api/accounts', accountsApi.accounts)
  const d = rules.data
  const paged = usePaged<Rule>(d?.rules ?? [])
  const [selection, setSelection] = useState<Selection | null>(null)
  const [error, setError] = useState('')
  const [stale, setStale] = useState(false)
  const [duplicate, setDuplicate] = useState<{ rule: Rule; rev: string }>()
  const [busy, setBusy] = useState(false)
  const list = useRef<HTMLUListElement>(null)
  const add = useRef<HTMLButtonElement>(null)
  const notice = useRef<HTMLDivElement>(null)
  const returnFocus = useRef<ReturnFocus | null>(null)
  const locked = busy || rules.busy || !!rules.error
  const confirming = selection?.kind === 'delete' ? selection.rule.index : null
  const clearError = () => { setError(''); setStale(false); setDuplicate(undefined) }
  const conflict = () => {
    clearError()
    setSelection(null)
    setStale(true)
    returnFocus.current = 'notice'
  }

  useLayoutEffect(() => {
    if (busy || rules.busy) return
    if ((selection && selection.rev !== d?.rev) || (duplicate && duplicate.rev !== d?.rev)) { conflict(); return }
    const focus = returnFocus.current
    if (!focus || selection) return
    const target = focus === 'notice' ? notice.current : focus === 'add' ? add.current
      : list.current?.querySelector<HTMLButtonElement>(`[data-rule-${focus.action}="${focus.index}"]`)
        ?? list.current?.querySelector<HTMLButtonElement>('li:last-child [data-rule-delete]')
    const destination = target ?? add.current ?? document.getElementById('rules-title')
    destination?.focus()
    returnFocus.current = null
  }, [selection, busy, rules.busy, d, duplicate, stale, error])

  const closeEditor = (index?: number) => {
    clearError()
    setSelection(null)
    if (index !== undefined && paged.pager.size) paged.pager.onPage(Math.floor(index / paged.pager.size) + 1)
    const target = index ?? selection?.rule?.index
    returnFocus.current = target === undefined ? 'add' : { action: 'edit', index: target }
  }
  const start = (value: Selection) => { clearError(); setSelection(value) }
  const change = async (operation: 'save' | 'delete' | 'toggle', rule?: Rule, draft?: RuleDraft) => {
    if (!d || locked || (selection && selection.rev !== d.rev)) return
    const context = readContext()
    setBusy(true)
    clearError()
    try {
      if (operation === 'delete' && rule && confirming === rule.index) {
        await queueApi.deleteRule(rule.index, d.rev)
        if (context !== readContext()) return
        setSelection(null)
        returnFocus.current = { action: 'delete', index: rule.index }
      } else if (operation === 'toggle' && rule) {
        const next = await queueApi.setRuleEnabled(rule.index, rule.enabled === false, d.rev)
        if (context !== readContext()) return
        acceptRead('/api/rules', next)
        returnFocus.current = { action: 'toggle', index: rule.index }
      } else if (operation === 'save' && draft) {
        const next = rule ? await queueApi.updateRule(rule.index, draft, d.rev)
          : await queueApi.createRule(draft.keywords.length === 1 ? { keyword: draft.keywords[0]!, account: draft.account } : draft, d.rev)
        if (context !== readContext()) return
        acceptRead('/api/rules', next)
        closeEditor(rule?.index ?? next.rules.at(-1)?.index)
      }
    } catch (failure) {
      if (context !== readContext()) return
      const fresh = failure instanceof ApiError && failure.status === 409 ? conflictList(failure.body) : null
      if (fresh) {
        acceptRead('/api/rules', fresh)
        conflict()
        return
      }
      const body = failure instanceof ApiError && failure.status === 400
        ? failure.body as { reason?: string; index?: number } | null : null
      const existing = body?.reason === 'duplicate_rule'
        ? d.rules.find(r => r.index === body.index) : undefined
      if (existing) {
        setDuplicate({ rule: existing, rev: d.rev })
        if (operation === 'toggle') returnFocus.current = 'notice'
        return
      }
      const fallback = t('规则未保存，请刷新后重试。', 'Changes could not be saved. Reload the rules.')
      setError(locale === 'en' ? fallback : publicErrorMessage(failure, fallback))
      if (operation !== 'save') { setSelection(null); returnFocus.current = 'notice' }
      if (!body) rules.retry()
    } finally {
      setBusy(false)
    }
  }

  const names = new Map(accounts.data?.groups.flatMap(group => group.rows.map(row => [row.account, row.cn_l2] as const)))
  const existingName = duplicate && (names.get(duplicate.rule.account) ?? duplicate.rule.account)
  const duplicateNotice = duplicate && <Banner role="alert" className="flex flex-wrap items-center gap-2">
    <span className="min-w-0 [overflow-wrap:anywhere]">{duplicate.rule.enabled === false
      ? t(`「${existingName}」有相同关键词的停用规则。`, `A disabled rule for ${existingName} uses these keywords.`)
      : t(`「${existingName}」已有相同关键词的规则。`, `A rule for ${existingName} already uses these keywords.`)}</span>
    <Button type="button" variant="outline" size="sm" disabled={locked} onClick={() => closeEditor(duplicate.rule.index)}>
      {t('查看已有规则', 'View existing rule')}
    </Button>
  </Banner>
  const columns = [t('匹配关键词', 'Match keywords'), t('收支类别', 'Category'), t('操作', 'Actions')]
  return (
    <Section id="rules-list">
      <div className="mb-5 flex flex-wrap items-center justify-between gap-3">
        <h1 id="rules-title" tabIndex={-1} className="m-0 text-body font-bold">{t('分类规则', 'Categorization rules')}</h1>
        {d && <Button ref={add} size="compact" disabled={locked || !!selection}
          onClick={() => start({ kind: 'edit', rev: d.rev })}>{t('新增规则', 'Add rule')}</Button>}
      </div>
      <ReadNotice error={rules.error} retained={!!d} retry={rules.retry}/>
      <ReadNotice error={accounts.error} retained={!!accounts.data} retry={accounts.retry}/>
      {selection?.kind !== 'edit' && (stale || error || duplicate) && <div ref={notice} tabIndex={-1} className="mb-3">
        {stale ? <Banner role="alert">{t('规则已变更，请重新选择。', 'Rules changed. Select a rule again.')}</Banner>
          : duplicateNotice ?? <Banner tone="bad">{error}</Banner>}
      </div>}
      {selection?.kind === 'edit' && <RuleEditor rule={selection.rule} accounts={accounts}
        busy={busy} locked={locked} error={error} duplicate={duplicateNotice} clearError={clearError}
        onSave={draft => void change('save', selection.rule, draft)} onClose={closeEditor}/>}
      {!d && rules.busy ? (
        <div className="flex flex-col gap-2">
          {[0, 1, 2, 3, 4].map(i => <Skeleton key={i} className="h-9 w-full"/>)}
        </div>
      ) : d && d.rules.length === 0 ? (
        <p className="m-0 text-sm text-ink-3">{t('暂无规则。', 'No rules yet.')}</p>
      ) : d ? (
        <>
          <div className={`hidden gap-x-4 text-min font-bold text-ink-3 sm:grid ${RULE_COLUMNS}`} data-rule-columns aria-hidden="true">
            {columns.map(label => <span key={label}>{label}</span>)}
          </div>
          <ul ref={list} aria-label={t('分类规则清单', 'Categorization rules')} className="m-0 mt-2 grid list-none gap-3 p-0">
            {paged.rows.map(r => (
              <li key={r.index} data-rule-index={r.index} aria-label={t(`第 ${r.index + 1} 条分类规则`, `Rule ${r.index + 1}`)}
                className="min-w-0 py-2">
                <dl className={`m-0 grid min-w-0 grid-cols-1 items-center gap-x-4 gap-y-2 ${RULE_COLUMNS}`}>
                  <div className="min-w-0">
                    <dt className={RULE_TERM}>{columns[0]}</dt>
                    <dd className="m-0 flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1 text-sm" id={`rule-${r.index}`} data-rule-column="keywords">
                      <span className="min-w-0 [overflow-wrap:anywhere]">{r.keywords.join(t('、', ', '))}</span>
                      {r.starter && <span className="text-min text-ink-3">{t('默认', 'Default')}</span>}
                      {r.enabled === false && <span className="text-min font-bold text-warn">{t('已停用', 'Disabled')}</span>}
                    </dd>
                  </div>
                  <div className="min-w-0">
                    <dt className={RULE_TERM}>{columns[1]}</dt>
                    <dd className="m-0" data-rule-column="category">
                      <div className="flex flex-wrap items-baseline gap-x-2 text-sm">
                        <span className="text-min text-ink-3">{r.account.startsWith('Income:') ? t('收入', 'Income') : t('支出', 'Expense')}</span>
                        <span className="min-w-0 font-bold [overflow-wrap:anywhere]" title={r.account}>{names.get(r.account) ?? r.account}</span>
                      </div>
                      {r.effective_from && <span className="text-min text-ink-3">{t(`${r.effective_from} 起生效`, `From ${r.effective_from}`)}</span>}
                    </dd>
                  </div>
                  {confirming !== r.index && <div>
                    <dt className="sr-only">{columns[2]}</dt>
                    <dd className="m-0 flex flex-wrap items-center gap-2" data-rule-column="actions">
                      <Button size="sm" variant="link" className="px-1.5" aria-describedby={`rule-${r.index}`}
                        disabled={locked || !!selection} data-rule-edit={r.index}
                        onClick={() => start({ kind: 'edit', rev: d.rev, rule: r })}>{t('编辑', 'Edit')}</Button>
                      <Button size="sm" variant="link" className="px-1.5" aria-describedby={`rule-${r.index}`}
                        disabled={locked || !!selection} data-rule-toggle={r.index}
                        title={r.enabled === false ? t('恢复后续匹配', 'Resume matching') : t('暂停后续匹配，已入账分录不变。', 'Pause matching. Posted entries stay unchanged.')}
                        onClick={() => void change('toggle', r)}>{r.enabled === false ? t('启用', 'Enable') : t('停用', 'Disable')}</Button>
                      <Button size="icon-sm" variant="ghost" className="text-ink-3" data-rule-delete={r.index}
                        title={t('删除', 'Remove')} aria-label={t('删除', 'Remove')} aria-describedby={`rule-${r.index}`}
                        disabled={locked || !!selection} onClick={() => start({ kind: 'delete', rev: d.rev, rule: r })}>
                        <Trash2 aria-hidden="true"/>
                      </Button>
                    </dd>
                  </div>}
                </dl>
                {confirming === r.index && (
                  <div className="mt-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-input bg-neg-bg px-3 py-2"
                    role="group" aria-label={t('删除此分类规则', 'Remove this rule')}>
                    <p className="m-0 text-balance text-sm text-ink-2">
                      {r.enabled === false ? t('删除后无法重新启用。', 'A removed rule cannot be re-enabled.')
                        : t('已入账分录不变。受影响的待入账交易需重新核对。', 'Posted entries stay unchanged. Review affected unposted transactions.')}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      <Button size="sm" variant="outline" disabled={busy} autoFocus onClick={() => {
                        returnFocus.current = { action: 'delete', index: r.index }
                        setSelection(null)
                      }}>{t(...common.cancel)}</Button>
                      <Button size="sm" variant="danger-solid" loading={busy} disabled={locked}
                        onClick={() => void change('delete', r)}>{t('确认删除', 'Confirm removal')}</Button>
                    </div>
                  </div>
                )}
              </li>
            ))}
          </ul>
          <div inert={busy || !!selection}><Pager {...paged.pager} unit="rule" topId="rules-list" className="mt-4"/></div>
        </>
      ) : null}
    </Section>
  )
}
