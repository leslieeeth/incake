import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { X } from 'lucide-react'
import type { AccountGroup, Rule } from '../api/types'
import { common, useI18n } from '../i18n'
import { enterSubmits } from '../lib/form'
import { AccountPicker } from './AccountPicker'
import { Field } from './Field'
import { ReadNotice } from './ReadNotice'
import { Banner } from './layout/Banner'
import { Button } from './ui/button'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from './ui/dialog'
import { Input } from './ui/input'

export type RuleDraft = { keywords: string[]; account: string }

export function RuleEditor({ rule, accounts, busy, locked, error, duplicate, clearError, onSave, onClose }: {
  rule?: Rule
  accounts: { data: { groups: AccountGroup[] } | null; error: string | null; busy: boolean; retry: () => void }
  busy: boolean
  locked: boolean
  error: string
  duplicate: ReactNode
  clearError: () => void
  onSave: (draft: RuleDraft) => void
  onClose: () => void
}) {
  const { t } = useI18n()
  const [values, setValues] = useState(rule?.keywords.length ? rule.keywords : [''])
  const [account, setAccount] = useState(rule?.account ?? '')
  const [searching, setSearching] = useState(false)
  const group = accounts.data?.groups.find(g => g.rows.some(row => row.account === account))
  const keywords = values.map(value => value.trim())
  const repeated = keywords.findIndex((k, i) => !!k && keywords.indexOf(k) !== i)
  const unchanged = rule && rule.account === account && keywords.length === rule.keywords.length
    && keywords.every((k, i) => k === rule.keywords[i])
  const blocked = locked || !group || searching || accounts.busy || !!accounts.error || !!unchanged
    || repeated !== -1 || keywords.includes('') || !!duplicate
  const inputs = useRef<HTMLFieldSetElement>(null)
  const nextInput = useRef<number | null>(null)
  useLayoutEffect(() => {
    if (nextInput.current !== null) {
      inputs.current?.querySelectorAll('input')[nextInput.current]?.focus()
      nextInput.current = null
    }
  }, [values])
  const change = (next: string[], focus: number | null = null) => {
    clearError()
    nextInput.current = focus
    setValues(next)
  }

  return <Dialog open onOpenChange={open => { if (!open && !busy) onClose() }}>
    <DialogContent scrollable finalFocus={false} showCloseButton={!busy} className="grid-cols-1 sm:max-w-md">
      <DialogHeader>
        <DialogTitle className="m-0">{rule ? t('编辑规则', 'Edit rule') : t('新增规则', 'Add rule')}</DialogTitle>
      </DialogHeader>
      <form className="grid min-w-0 gap-4" {...enterSubmits(() => onSave({ keywords, account }), blocked)}>
        <fieldset ref={inputs} className="m-0 min-w-0 border-0 p-0">
          <legend className="mb-1.5 p-0 text-min text-ink-3">
            {values.length > 1 ? t('匹配任一关键词', 'Match any keyword') : t('关键词', 'Keyword')}
          </legend>
          <div className="grid gap-2">
            {values.map((value, i) => <div className="flex items-start gap-2" key={i}>
              <div className="min-w-0 flex-1">
                <Field labelHidden label={values.length === 1 ? t('关键词', 'Keyword') : t(`关键词 ${i + 1}`, `Keyword ${i + 1}`)}
                  error={repeated === i ? t('关键词重复。', 'Duplicate keyword.') : undefined}>
                  <Input data-rule-keyword={i} autoFocus={i === 0} value={value} disabled={busy}
                    onChange={event => change(values.map((k, j) => i === j ? event.target.value : k))}/>
                </Field>
              </div>
              {values.length > 1 && <Button type="button" variant="ghost" size="icon" disabled={busy}
                data-rule-remove-keyword={i} aria-label={t(`移除关键词 ${i + 1}`, `Remove keyword ${i + 1}`)}
                onClick={() => change(values.filter((_, j) => i !== j), Math.min(i, values.length - 2))}>
                <X aria-hidden="true"/>
              </Button>}
            </div>)}
          </div>
          <Button type="button" variant="link" size="sm" className="mt-1 px-0"
            disabled={busy || keywords.includes('')} onClick={() => change([...values, ''], values.length)}>
            {t('添加关键词', 'Add keyword')}
          </Button>
        </fieldset>
        <Field label={t('收支类别', 'Category')}
          hint={searching && account ? t('请从列表选择类别。', 'Choose a category from the list.') : undefined}
          error={!accounts.busy && !accounts.error && account && !group ? t('类别已不可用，请另选。', 'Choose an available category.') : undefined}>
          <AccountPicker groups={accounts.data?.groups ?? []} value={account} disabled={busy || accounts.busy || !!accounts.error}
            currentLabel={account} placeholder={t('搜索收支类别', 'Search income and expense categories')}
            onSearchChange={() => { clearError(); setSearching(true) }}
            onPick={value => { clearError(); setSearching(false); setAccount(value) }}/>
        </Field>
        <ReadNotice error={accounts.error} retry={accounts.retry}/>
        {rule && (rule.enabled === false || rule.effective_from) && <div className="flex flex-wrap gap-x-3 text-min text-ink-2">
          {rule.enabled === false && <span>{t('保存后仍停用', 'Stays disabled after saving')}</span>}
          {rule.effective_from && <span>{t(`适用于 ${rule.effective_from} 起的交易`, `For transactions from ${rule.effective_from}`)}</span>}
        </div>}
        {duplicate}
        {error && <Banner tone="bad">{error}</Banner>}
        <DialogFooter>
          <Button type="button" variant="outline" disabled={busy} onClick={() => onClose()}>{t(...common.cancel)}</Button>
          <Button type="submit" loading={busy} disabled={blocked}>{t('保存规则', 'Save rule')}</Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}
