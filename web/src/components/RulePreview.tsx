import { CakeWait } from './CakeWait'

import { useI18n, type Translate } from '../i18n'
import { useEffect, useRef, useState } from 'react'

import { queueApi } from '../api/queue'
import { publicErrorMessage } from '../api/errors'
import { RULE_PREVIEW_WIDE } from '../api/constants'
import type { RulePreview as Preview } from '../api/types'
import { Amount } from './Amount'
import { Button } from './ui/button'

type Result = { key: string; data: Preview }
type Failure = { key: string; message: string }

function Bar({ label, n, tone }: { label: string; n: number; tone?: string }) {
  const { t: uiText } = useI18n()
  return (
    <div className="flex min-w-0 items-center gap-3 py-0.5 text-min">
      <span className="w-44 max-w-[65%] shrink-0 text-ink-3">{label}</span>
      <span className={`tnum ${tone ?? 'text-ink'}`}>{uiText(`${n} 笔`, `${n} ${n === 1 ? 'transaction' : 'transactions'}`)}</span>
    </div>
  )
}

function statusText(s: Preview['samples'][number], t: Translate): string {
  switch (s.status) {
    case 'would_change': return t('会改变类别', 'Category would change')
    case 'protected_decision': return t('保留已保存决定', 'Saved decision stays in place')
    case 'blocked_higher':
    case 'blocked_earlier': {
      const reason = s.status === 'blocked_higher'
        ? t('被更高优先级规则阻挡', 'A higher-priority rule takes precedence')
        : t('被更早的同级规则阻挡', 'An earlier rule with the same priority takes precedence')
      const retained = s.blocked_by?.account_cn
      return retained && retained !== s.current_cn ? t(`${reason}，保持 ${retained}`, `${reason}; keeps ${retained}`) : reason
    }
    case 'invalid_direction': return t('当前方向不适用，类别不变', 'Rule does not apply to this transaction direction; category stays the same')
    case 'unsupported_source': return t('此来源不支持该规则，类别不变', 'This source does not support the rule; category stays the same')
    case 'unchanged': return t('保持当前类别', 'Current category stays the same')
  }
}

export function RulePreview({
  month, keywords, account, excludeId, onBlocked, onOnlyThis,
}: {
  month: string; keywords: string[]; account: string; excludeId?: string
  onBlocked?: (blocked: boolean) => void; onOnlyThis?: () => void
}) {
  const { locale, t: uiText } = useI18n()

  const inputKey = JSON.stringify([month, keywords, account, excludeId ?? null])
  const identity = useRef({ key: inputKey, generation: 0 })
  if (identity.current.key !== inputKey) {
    identity.current = { key: inputKey, generation: identity.current.generation + 1 }
  }
  const valid = keywords.some((keyword) => Boolean(keyword)) && Boolean(account)
  const [result, setResult] = useState<Result | null>(null)
  const [failure, setFailure] = useState<Failure | null>(null)
  const [retry, setRetry] = useState(0)
  const requestKey = JSON.stringify([inputKey, identity.current.generation, retry])

  useEffect(() => {
    if (!valid) {
      setResult(null)
      setFailure(null)
      return
    }
    let stale = false
    const timer = setTimeout(() => {
      queueApi.rulePreview(month, keywords, account, excludeId)
        .then((data) => { if (!stale) { setResult({ key: requestKey, data }); setFailure(null) } })
        .catch((error: unknown) => {
          if (!stale) {
            setFailure({ key: requestKey, message: publicErrorMessage(error, '暂时无法预览此规则。') })
          }
        })
    }, 250)
    return () => { stale = true; clearTimeout(timer) }
  }, [requestKey])

  const currentResult = result?.key === requestKey ? result.data : null
  const blocked = valid && (!currentResult || currentResult.duplicate_rule)
  useEffect(() => {
    onBlocked?.(blocked)
    return () => onBlocked?.(false)
  }, [blocked, onBlocked])
  if (!valid) return null

  const currentFailure = failure?.key === requestKey ? failure : null
  if (!currentResult) {
    return (
      <div className="mt-2 rounded-input bg-bg-neutral px-3.5 py-2.5 text-min" aria-live="polite">
        {currentFailure ? (
          <div className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="min-w-0 flex-1 text-neg" role="alert">{locale === 'en' ? 'Could not load the rule preview.' : currentFailure.message}</span>
            <Button size="sm" variant="outline" onClick={() => setRetry((n) => n + 1)}>{uiText("重试预览", "Retry preview")}</Button>
          </div>
        ) : <CakeWait compact label={uiText('影响正在更新…', 'Updating rule preview…')} />}
      </div>
    )
  }

  const p = currentResult
  if (p.duplicate_rule) {
    const message = p.disabled_duplicate
      ? uiText('相同规则已停用。', 'This rule is disabled.')
      : p.future_duplicate
        ? uiText(`已有规则从 ${p.future_duplicate} 起生效。`, `An existing rule starts in ${p.future_duplicate}.`)
        : p.pending_duplicate
          ? uiText('另一笔交易已指定这组关键词。', 'Another transaction already uses these keywords.')
          : p.conflicting_account
            ? uiText('这组关键词已用于其他类别。', 'These keywords already point to a different category.')
            : uiText('规则已存在。', 'This rule already exists.')
    return (
      <div data-rule-preview className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-min">
        <span role="alert" className="text-warn">{message}</span>
        {onOnlyThis
          ? <Button type="button" variant="link" size="sm" onClick={onOnlyThis}>{uiText('仅分类本笔', 'Only this transaction')}</Button>
          : <span>{uiText('移除关键词可仅分类本笔。', 'Remove the keywords to categorize only this transaction.')}</span>}
      </div>
    )
  }
  return (
    <div className="mt-2 min-w-0 rounded-input bg-bg-neutral px-3.5 py-2.5" data-rule-preview>
      <Bar label={uiText('本月匹配', 'Matches this month')} n={p.total} />
      {p.taken_by_higher > 0 && <Bar label={uiText("被更高优先级规则阻挡", "Overridden by a higher priority rule")} n={p.taken_by_higher} tone="text-ink-3" />}
      {p.taken_by_same_earlier > 0 && <Bar label={uiText("被更早的同级规则阻挡", "Overridden by an earlier rule of equal priority")} n={p.taken_by_same_earlier} tone="text-ink-3" />}
      {p.total > 0 && p.effective === 0
        ? <p className="m-0 py-0.5 text-min text-ink-3">{uiText("本月预计没有类别变化。", "No category changes expected this month.")}</p>
        : <Bar label={uiText("本月预计改变类别", "Expected category changes this month")} n={p.effective} tone={p.effective > 0 ? 'text-pos' : 'text-ink-3'} />}
      {p.total > RULE_PREVIEW_WIDE && <p className="mt-2 mb-0 text-tiny leading-notes text-neg">{uiText('匹配过多，可细化关键词。', 'Narrow the keyword to reduce matches.')}</p>}

      {p.samples.length > 0 && (
        <details className="mt-2.5">
          <summary className="cursor-pointer text-min font-bold text-forest">{uiText('查看匹配样本', 'View sample matches')}</summary>
          {p.samples.length < p.total && <p className="mt-1 mb-0 text-tiny text-ink-3">{uiText(`显示前 ${p.samples.length} 笔，共 ${p.total} 笔`, `Showing ${p.samples.length} of ${p.total} matches`)}</p>}
          <div className="mt-1.5 flex min-w-0 flex-col">
            {p.samples.map((s) => {
              const payee = s.payee || ''
              const display = s.display_narration || ''
              const narration = s.narration || ''
              const missing = uiText('原件未提供', 'Not provided')
              return (
                <article key={s.id} className="grid min-w-0 grid-cols-1 gap-x-3 gap-y-1 py-2 text-min sm:grid-cols-[5rem_minmax(0,1fr)_minmax(8rem,auto)] sm:items-start">
                  <time className="whitespace-nowrap text-ink-3 tnum" dateTime={s.date}>{s.date || missing}</time>
                  <div className="min-w-0 [overflow-wrap:anywhere] text-ink">
                    <div>{payee || missing}</div>
                    {display && <div className="text-ink-2">{display}</div>}
                    {narration && (
                      <details className="mt-0.5 text-tiny text-ink-3">
                        <summary className="cursor-pointer">{uiText("查看原始摘要", "View original memo")}</summary>
                        <p className="mb-0 mt-1 [overflow-wrap:anywhere]">{narration}</p>
                      </details>
                    )}
                  </div>
                  <div className="min-w-0 [overflow-wrap:anywhere] text-right">
                    {s.amount === null
                      ? <span className="font-num tnum text-ink-3">{missing}{s.currency && <span className="ml-2">{s.currency}</span>}</span>
                      : <>
                          <Amount raw={s.amount} align="right" tone="none" ccy={s.currency ?? undefined} overflow="scroll" />
                          {s.currency === null && <span className="ml-1 text-tiny text-ink-3">{uiText("币种未提供", "Currency unavailable")}</span>}
                        </>}
                  </div>
                  <div className="col-span-full grid min-w-0 grid-cols-1 gap-x-3 gap-y-1 text-tiny sm:grid-cols-[5rem_minmax(0,1fr)_minmax(8rem,auto)]">
                    <span className="text-ink-3">{uiText("资金账户", "Funding account")}</span>
                    <span className="min-w-0 [overflow-wrap:anywhere] text-ink-2">{s.account_cn || missing}</span>
                    <span className="min-w-0 [overflow-wrap:anywhere] sm:text-right" data-preview-status={s.status}>{statusText(s, uiText)}</span>
                    <span className="text-ink-3">{uiText('当前类别', 'Current category')}</span>
                    <span className="min-w-0 [overflow-wrap:anywhere] text-ink-2">{s.current_cn || missing}</span>
                    <span className="min-w-0 [overflow-wrap:anywhere] sm:text-right">{uiText('候选类别：', 'Suggested category: ')}{s.target_cn || missing}</span>
                  </div>
                </article>
              )
            })}
          </div>
        </details>
      )}
    </div>
  )
}
