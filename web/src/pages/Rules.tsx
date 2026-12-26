import { useLayoutEffect, useRef, useState } from 'react'

import { useRead } from '../api/useRead'
import { acceptRead, readContext } from '../api/readCache'
import { queueApi } from '../api/queue'
import { accountsApi } from '../api/accounts'
import { ApiError, publicErrorMessage } from '../api/errors'
import type { Rule, RuleConflictBody, RuleList } from '../api/types'
import {
  Section, SECTION_GAP,
} from '../components/layout/Section'
import { Pager, usePaged } from '../components/Pager'
import { Badge } from '../components/ui/badge'
import { Button } from '../components/ui/button'
import { AccountPicker } from '../components/AccountPicker'
import { Field } from '../components/Field'
import { MonthInput, localMonth } from '../components/MonthInput'
import { Input } from '../components/ui/input'
import { Checkbox } from '../components/ui/checkbox'
import { Skeleton } from '../components/ui/skeleton'
import { Banner } from '../components/layout/Banner'
import { ReadNotice } from '../components/ReadNotice'
import { useI18n } from '../i18n'

const RULE_COLUMNS = 'sm:grid-cols-[minmax(0,2fr)_minmax(4.5rem,0.7fr)_minmax(0,1.5fr)_10rem]'
const RULE_TERM = 'mb-0.5 text-min text-ink-3 sm:sr-only'

function conflictList(body: unknown): RuleList | null {
  const r = (body as RuleConflictBody | null)?.rules
  return r && Array.isArray(r.rules) ? r : null
}

export function RulesPage() {
  const { t } = useI18n()
  const rules = useRead('/api/rules', queueApi.rules)
  const accounts = useRead('/api/accounts', accountsApi.accounts)
  const d = rules.data
  const [commandError, setCommandError] = useState('')
  const [stale, setStale] = useState(false)
  const [selection, setSelection] = useState<{ index: number; revision: string } | null>(null)
  const [draft, setDraft] = useState<{ keyword: string; account: string; effective_from: string } | null>(null)
  const [busy, setBusy] = useState(false)
  const list = useRef<HTMLUListElement>(null)
  const returnIndex = useRef<number | null>(null)
  const confirming = selection && selection.revision === d?.rev ? selection.index : null
  const canChange = !busy && !rules.busy && !rules.error
  useLayoutEffect(() => {
    if (confirming !== null || returnIndex.current === null || busy || rules.busy) return
    const buttons = list.current?.querySelectorAll<HTMLButtonElement>('[data-rule-delete]')
    const next = list.current?.querySelector<HTMLButtonElement>(`[data-rule-delete="${returnIndex.current}"]`)
    const target = next ?? (buttons?.length ? buttons[buttons.length - 1] : document.getElementById('rules-title'))
    target?.focus()
    returnIndex.current = null
  }, [confirming, busy, rules.busy, d])

  const names = new Map(accounts.data?.groups.flatMap(group =>
    group.rows.map(row => [row.account, row.cn_l2] as const)))
  const cnOf = (account: string) => names.get(account) ?? account
  const columns = [t('匹配关键词', 'Match keywords'), t('优先级', 'Priority'),
    t('分类及生效期', 'Category and effective date'), t('操作', 'Actions')]
  const paged = usePaged<Rule>(d?.rules ?? [])

  const change = async (send: () => Promise<unknown>, removed?: number) => {
    if (!canChange || (removed !== undefined && confirming !== removed)) return
    const context = readContext()
    setBusy(true)
    setCommandError('')
    setStale(false)
    try {
      await send()
      if (context !== readContext()) return
      if (removed !== undefined) returnIndex.current = removed
      if (draft && paged.pager.size) paged.pager.onPage(Math.floor(paged.total / paged.pager.size) + 1)
      setDraft(null)
    } catch (error) {
      if (context !== readContext()) return
      const fresh = error instanceof ApiError && error.status === 409 ? conflictList(error.body) : null
      if (fresh) {
        acceptRead('/api/rules', fresh)
        setStale(true)
      } else {
        setCommandError(publicErrorMessage(error, t('规则未保存，请刷新后重试。', 'Changes could not be saved. Reload the rules.')))
        rules.retry()
      }
    } finally {
      setSelection(null)
      setBusy(false)
    }
  }

  return (
    <div className={SECTION_GAP}>
      <Section id="rules-list">
        <h1 id="rules-title" tabIndex={-1} className="sr-only">{t('分类规则', 'Categorization rules')}</h1>
        <div>
          <ReadNotice error={rules.error} retained={Boolean(d)} retry={rules.retry} />
          {commandError && <Banner tone="bad">{commandError}</Banner>}
          {stale && <Banner tone="warn">{t('规则已变更，请重新选择。', 'Rules changed. Select a rule again.')}</Banner>}

          {d && <div className="mb-5 grid gap-3">
            <p className="m-0 text-sm text-ink-3">{t('规则变更会影响后续匹配，已入账分录不变。', 'Changes affect future matches. Posted entries stay unchanged.')}</p>
            {draft ? <div className="grid gap-3 sm:grid-cols-3">
              <Field label={t('关键词', 'Keyword')}>
                <Input autoFocus value={draft.keyword} disabled={busy}
                  onChange={e => setDraft({ ...draft, keyword: e.target.value })} />
              </Field>
              <Field label={t('收支类别', 'Category')}>
                <AccountPicker groups={accounts.data?.groups ?? []} value={draft.account} disabled={busy}
                  onPick={account => setDraft({ ...draft, account })} />
              </Field>
              <Field label={t('生效月份', 'Effective month')}>
                <MonthInput value={draft.effective_from} disabled={busy} label={t('生效月份', 'Effective month')}
                  onChange={effective_from => setDraft({ ...draft, effective_from })} />
              </Field>
              <div className="flex gap-2 sm:col-span-3">
                <Button disabled={!canChange || !draft.keyword.trim() || !names.has(draft.account)}
                  onClick={() => void change(() => queueApi.createRule(draft, d.rev))}>{t('保存规则', 'Save rule')}</Button>
                <Button variant="outline" disabled={busy} onClick={() => { setDraft(null); setCommandError('') }}>{t('取消', 'Cancel')}</Button>
              </div>
            </div> : <Button className="justify-self-start" variant="outline" disabled={!canChange || confirming !== null}
              onClick={() => setDraft({ keyword: '', account: '', effective_from: localMonth() })}>
              {t('新增规则', 'Add rule')}
            </Button>}
            <ReadNotice error={accounts.error} retained={Boolean(accounts.data)} retry={accounts.retry} />
          </div>}

          {!d && rules.busy ? (
            <div className="flex flex-col gap-2">
              {[0, 1, 2, 3, 4].map((i) => <Skeleton key={i} className="h-9 w-full" />)}
            </div>
          ) : d && d.rules.length === 0 ? (
            <p className="m-0 text-sm text-ink-3">
              {t('暂无规则。也可以在核对交易时按关键词创建。', 'No rules yet. You can also create a keyword rule when reviewing a transaction.')}
            </p>
          ) : d ? (
            <>
              <div className={`hidden gap-x-4 text-min font-bold text-ink-3 sm:grid ${RULE_COLUMNS}`}
                data-rule-columns aria-hidden="true">
                {columns.map(label => <span key={label}>{label}</span>)}
              </div>
              <ul ref={list} aria-label={t('分类规则清单', 'Categorization rules')} className="m-0 mt-2 grid list-none gap-3 p-0">
                {paged.rows.map(r => (
                  <li key={r.index} aria-label={t(`第 ${r.index + 1} 条分类规则`, `Rule ${r.index + 1}`)}
                    className="min-w-0 py-2">
                    <dl className={`m-0 grid min-w-0 grid-cols-[minmax(0,1fr)_auto] gap-x-4 gap-y-2 sm:items-start ${RULE_COLUMNS}`}>
                      <div className="col-span-2 min-w-0 sm:col-auto">
                        <dt className={RULE_TERM}>{columns[0]}</dt>
                        <dd className="m-0 flex min-w-0 flex-wrap items-center gap-1.5" data-rule-column="keywords">
                          {r.keywords.map((keyword, index) => (
                            <Badge key={index} variant="outline" className="max-w-full whitespace-normal font-normal [overflow-wrap:anywhere]">
                              {keyword}
                            </Badge>
                          ))}
                        </dd>
                      </div>
                      <div className="col-start-2 row-start-2 sm:col-auto sm:row-auto">
                        <dt className={RULE_TERM}>{columns[1]}</dt>
                        <dd className="m-0 text-sm text-ink tnum" data-rule-column="priority">{r.starter ? t('默认', 'Default') : r.priority}</dd>
                      </div>
                      <div className="col-start-1 row-start-2 min-w-0 sm:col-auto sm:row-auto">
                        <dt className={RULE_TERM}>{columns[2]}</dt>
                        <dd className="m-0" data-rule-column="category">
                          <p className="m-0 text-sm font-bold text-ink [overflow-wrap:anywhere]" title={r.account}>{cnOf(r.account)}</p>
                          <p className="m-0 text-min text-ink-3">
                            {r.effective_from ? t(`${r.effective_from} 起生效`, `From ${r.effective_from}`)
                              : t('自始生效', 'Always effective')}
                          </p>
                        </dd>
                      </div>
                      {confirming !== r.index && <div>
                        <dt className="sr-only">{columns[3]}</dt>
                        <dd className="m-0 flex flex-wrap items-center gap-3" data-rule-column="actions">
                          <label className="flex items-center gap-1.5 text-sm">
                            <Checkbox checked={r.enabled !== false} disabled={!canChange || !!draft || confirming !== null}
                              onCheckedChange={enabled => void change(() => queueApi.setRuleEnabled(r.index, enabled, d.rev))} />
                            {t('启用', 'Enabled')}
                            <span className="sr-only">{r.keywords.join(', ')}</span>
                          </label>
                          <Button type="button" size="sm" variant="danger"
                            data-rule-delete={r.index} disabled={!canChange || !!draft}
                            onClick={() => { setSelection({ index: r.index, revision: d.rev }); setStale(false) }}>
                            {t('删除', 'Remove')}
                          </Button>
                        </dd>
                      </div>}
                    </dl>
                    {confirming === r.index && (
                      <div className="mt-3 flex flex-wrap items-center justify-between gap-x-4 gap-y-2 rounded-input bg-neg-bg px-3 py-2" role="group" aria-label={t('删除此分类规则', 'Remove this rule')}>
                        <p className="m-0 text-balance text-sm text-ink-2">
                          {t('已入账分录不变。受影响的待入账交易需重新核对。', 'Posted entries stay unchanged. Review affected unposted transactions.')}
                        </p>
                        <div className="flex flex-wrap gap-2">
                          <Button type="button" size="sm" variant="outline" disabled={busy} autoFocus
                                  onClick={() => {
                                    returnIndex.current = r.index
                                    setSelection(null)
                                  }}>
                            {t('取消', 'Cancel')}
                          </Button>
                          <Button type="button" size="sm" variant="danger-solid" disabled={!canChange}
                                  onClick={() => { void change(() => queueApi.deleteRule(r.index, d.rev), r.index) }}>
                            {t('确认删除', 'Confirm removal')}
                          </Button>
                        </div>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
              <Pager {...paged.pager} unit="rule" className="mt-4" />
            </>
          ) : null}
        </div>
      </Section>
    </div>
  )
}
