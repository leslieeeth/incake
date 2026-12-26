import { useI18n } from "../../i18n"
import { formatSourceAmount } from '../../lib/presentation/amount'
import { CategoryBranch } from './CategoryBranch'
import { TransferBranch } from './TransferBranch'
import { RepaymentBranch } from './RepaymentBranch'
import { RefundBranch } from './RefundBranch'
import { BorrowingBranch, RefundDeclaration } from './BorrowingBranch'
import { ExternalBranch } from './ExternalBranch'
import { RuleLearningFields } from './RuleLearningFields'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { queueApi, type DurablePreviewProjection } from '../../api/queue'
import { ApiError, publicErrorMessage } from '../../api/errors'
import { mergeRoundWhy, reconfirmCn, UNDO_DECISION_CONFIRM, UNDO_DECISION_CTA } from '../../api/labels'
import type { AccountCreated, AccountCreationSide, AccountGroup, Decision, QueueDirection, QueueGroup, QueueDoc, Vocab } from '../../api/types'
import { ApprovedPurposeDetails, isApprovedPurpose } from '../ApprovedPurpose'
import { TransactionForm, TransactionFormRow } from '../TransactionForm'
import { ChoiceGroup } from '../ChoiceGroup'
import { Field } from '../Field'
import { Select, SelectTrigger, SelectValue, SelectContent, SelectItem } from '../ui/select'
import { NewPartyLiabilityDialog } from '../NewPartyLiabilityDialog'
import { NewCategoryDialog } from '../NewCategoryDialog'
import { firstSuggestedKeyword, transactionTitle } from '../../lib/transactionDisplay'
import { Banner } from '../layout/Banner'
import { Amount } from '../Amount'
import { TransactionMoney } from '../TransactionMoney'
import { Button } from '../ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '../ui/dropdown-menu'
import { enterSubmits } from '../../lib/form'
import { BASE, navigate } from '../../router'
import { categoryGroups, decisionErrorField, equalValue, newDraft, projection, refundNeedsReview, sameOriginal } from './reviewDraft'
import type { Branch, ReviewDraft } from './reviewDraft'
import { EvidenceRow, decisionSummary } from './DecisionEvidence'

import { DurableBranch } from './DurableBranch'
import { PrepaidBranch, prepaidReady } from './PrepaidBranch'
import { isResidualValid } from '../MethodYears'
const BRANCH_CN: Record<Branch, string> = {
  one_time_expense: '按原类别记为支出',
  category: '选择类别',
  transfer: '自有账户间转账',
  repayment: '还款',
  external: '经未记账账户消费',
  durable: '固定资产',
  prepaid: '按月分摊',
  refund: '收到退款',
  borrowing: '收到借款'
}
const ACTION_BRANCH: Record<string, Branch> = {
  category: 'category',
  confirmed: 'category',
  asset_transfer: 'transfer',
  repayment: 'repayment',
  external_purpose: 'external',
  durable: 'durable',
  prepaid: 'prepaid',
  refund: 'refund',
  borrowing: 'borrowing'
}

function BranchPills({
  options,
  value,
  onPick,
  disabled = false,
  categoryLabel,
  currentExpense,
  cardPayment,
  direction,
  suggestDurable,
  expenseSuggestion,
  compact
}: {
  options: Branch[]
  value: Branch | null
  onPick: (b: Branch) => void
  disabled?: boolean
  categoryLabel: string
  currentExpense: boolean
  cardPayment: boolean
  direction: QueueDirection
  suggestDurable: boolean
  expenseSuggestion?: string
  compact: boolean
}) {
  const { t: uiText } = useI18n()
  const paymentLabel = direction === 'in' ? '收款分类' : direction === 'out' ? '付款分类' : '选择科目'
  const items = options.map((branch) => ({
    value: branch,
    label: branch === 'prepaid' ? uiText('按月分摊', 'Spread over months')
      : branch === 'transfer' && cardPayment ? uiText('信用卡还款', 'Credit card repayment')
      : branch === 'category' && currentExpense ? uiText('计入当期', 'Expense now')
      : branch === 'category' ? (compact ? categoryLabel : suggestDurable ? '选择支出类别' : paymentLabel)
      : branch === 'one_time_expense' && expenseSuggestion
        ? uiText(`按规则记为「${expenseSuggestion}」`, `Use suggested expense “${expenseSuggestion}”`)
      : branch === 'refund' && !compact ? '关联退款原单' : BRANCH_CN[branch]
  }))
  const choose = (next: string | null) => {
    const choice = items.find((item) => item.value === next)
    if (choice) onPick(choice.value)
  }
  if (compact) return (
    <Field label={uiText("记账方式", "Posting method")}>
      <Select size="compact" items={items} value={value} disabled={disabled} onValueChange={choose}>
        <SelectTrigger className="w-40 max-w-full" data-branch-pills data-selected-branch={value ?? ''} aria-label={uiText("记账方式", "Posting method")}>
          <SelectValue placeholder={uiText("请选择记账方式", "Choose how to post")} />
        </SelectTrigger>
        <SelectContent align="start">
          {items.map(item => <SelectItem key={item.value} value={item.value} data-branch={item.value}>{item.label}</SelectItem>)}
        </SelectContent>
      </Select>
    </Field>
  )

  const commonOrder = suggestDurable
    ? ['durable', 'one_time_expense', 'category', 'transfer', 'prepaid']
    : ['category', 'prepaid', 'transfer', direction === 'in' ? 'refund' : 'repayment']
  const common = commonOrder.flatMap(branch => items.filter(item => item.value === branch))
  const more = items.filter(item => !common.includes(item))
  const selectedMore = more.find(item => item.value === value)
  return (
    <div data-branch-pills data-selected-branch={value ?? ''} className="min-w-0 space-y-1">
      <div className="flex min-w-0 flex-wrap items-start gap-1.5">
        {common.length > 0 && <ChoiceGroup label={uiText("记账方式", "Posting method")} wrap disabled={disabled}
          value={common.some(item => item.value === value) ? value : null} options={common} onChange={choose} />}
        {more.length > 0 && (
          <DropdownMenu size="compact">
            <DropdownMenuTrigger data-more-branches aria-label={selectedMore ? `更多记账方式，当前${selectedMore.label}` : uiText("更多记账方式", "More posting methods")}
              render={<Button type="button" size="compact" variant={selectedMore ? 'secondary' : 'outline'} disabled={disabled} />}>
              {selectedMore?.label ?? uiText("更多方式", "More options")}
            </DropdownMenuTrigger>
            <DropdownMenuContent className="w-max max-w-[calc(100vw-2rem)]">
              {more.map(item => <DropdownMenuItem key={item.value} data-branch={item.value} onClick={() => choose(item.value)}>
                {item.label}
              </DropdownMenuItem>)}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
    </div>
  )
}

interface DecisionEditorCommonProps {
  g: QueueGroup
  month: string
  entry: ReviewDraft
  queueRev: string
  onEdit: () => void
  vocab: Vocab | null
  reloadAccounts: () => Promise<{ groups: AccountGroup[]; vocab: Vocab } | null>
  onReloadQueue: () => Promise<Pick<QueueDoc, 'groups'> | null>

  cnOf: (account: string) => string

  saveField: string | null
  saveErr: string | null
  saveTone: 'warn' | 'bad'
  readError: string | null
  pendingSave: boolean
  active?: boolean

  correctionMode?: boolean
  durableProjection?: DurablePreviewProjection
  formSubmit?: { id: string; submit: () => void; blocked: boolean }
  formTail?: ReactNode
  allowUnchanged?: boolean
  currentCategoryName?: string
  onReadyChange?: (ready: boolean) => void
}
type QueueDecisionCardProps = DecisionEditorCommonProps & {
  embeddedEditor?: false
  onViewGroup: (id: string) => void
  groupExists: (id: string) => boolean
  onDecide: (d: Decision) => Promise<QueueGroup | null>
  onUndo: () => void
  onNext: () => void
  nextDisabled: boolean
  nextLabel: string | null
  progress?: (editing: boolean) => string
  cardRef: (element: HTMLDivElement | null) => void
}
type DecisionEditorProps = QueueDecisionCardProps | (DecisionEditorCommonProps & {
  embeddedEditor: true
  onViewGroup?: never
  groupExists?: never
  onDecide?: never
  onUndo?: never
  onNext?: never
  nextDisabled?: never
  nextLabel?: never
  progress?: never
  cardRef?: never
})

export function QueueDecisionCard(props: QueueDecisionCardProps) {
  return <DecisionEditor {...props}/>
}

export function DecisionEditor({
  g,
  month,
  entry,
  queueRev,
  onEdit,
  onViewGroup,
  groupExists,
  vocab,
  reloadAccounts,
  onReloadQueue,
  cnOf,
  saveField,
  saveErr,
  saveTone,
  readError,
  pendingSave,
  active = true,
  onDecide,
  onUndo,
  onNext,
  nextDisabled,
  nextLabel,
  progress,
  cardRef,
  correctionMode = false,
  durableProjection,
  embeddedEditor = false,
  allowUnchanged = false,
  currentCategoryName,
  onReadyChange,
  formSubmit,
  formTail
}: DecisionEditorProps) {
  const { t: uiText } = useI18n()
  const row = g.rows[0]
  const savingDraft = useRef(false)
  const mounted = useRef(true)
  const [, repaint] = useState(0)
  const update = (patch: Partial<ReviewDraft>, edit = true) => {
    Object.assign(entry, patch)
    if (edit) {
      entry.picked ??= branch
      entry.epoch++
      entry.dirty = true
      entry.saved = false
      onEdit()
    }
    repaint((v) => v + 1)
  }
  const { draft, teach, kw, picked, conflict: remoteChanged } = entry
  const keywordEdited = useRef(false)
  const localSave = pendingSave ? 'saving' : entry.saved ? 'saved' : 'idle'
  const [categoryDialog, setCategoryDialog] = useState<AccountCreationSide | 'interest' | 'both' | null>(
    null
  )
  const categoryEpoch = useRef<number | null>(null)
  const [categorySearch, setCategorySearch] = useState('')
  const [categoryInitialName, setCategoryInitialName] = useState('')
  const categoryReturnFocus = useRef<HTMLElement | null>(null)
  const openCategory = (
    side: AccountCreationSide | 'interest' | 'both',
    trigger = document.activeElement
  ) => {
    categoryReturnFocus.current = trigger instanceof HTMLElement ? trigger : null
    categoryEpoch.current = entry.epoch
    setCategoryInitialName(side === 'interest' ? '贷款利息' : categorySearch)
    setCategoryDialog(side)
  }
  const [categoryFeedback, setCategoryFeedback] = useState<string | null>(null)
  const [asking, setAsking] = useState(false)
  const [partyDialogEpoch, setPartyDialogEpoch] = useState<number | null>(null)
  const [partyFeedback, setPartyFeedback] = useState<string | null>(null)
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
    }
  }, [])
  const editDraft = (patch: Partial<Decision>) => {
    if (editingDisabled) return
    update({ draft: { ...entry.draft, ...patch } })
  }
  const actions = g.actions
  const actionsReady = !!actions && Array.isArray(actions.allowed)
  const counterAccounts = actions?.counter_accounts ?? []
  const counterAccount = counterAccounts.find((candidate) => candidate.account === draft.account)
  const options = new Set<Branch>(actionsReady ? actions.allowed.flatMap((action) => ACTION_BRANCH[action] ?? []) : [])
  const confirmAllowed = actionsReady && actions.allowed.includes('confirm')
  if (confirmAllowed || counterAccounts.length > 0 || actions?.can_create_counter_account) options.add('category')
  const durableIssue = actions?.durable_issue
  const suggestedDurable = g.reason === 'durable-confirm'
  if (suggestedDurable && options.has('durable')) {
    options.add('one_time_expense')
    if (durableIssue && durableIssue.code !== 'missing_rate') options.delete('durable')
  }
  const pendingDurable = g.decision.durable === true && options.has('durable') && durableIssue?.code === 'missing_rate'
  const pendingRefund = refundNeedsReview(g)
  const savedCounter = g.decision_account_kind === 'counter' ||
    (g.decision.account && counterAccounts.some((candidate) => candidate.account === g.decision.account))
  const savedOneTimeExpense = suggestedDurable && g.decision.durable === false && !g.decision.account
  const decided = pendingRefund ? 'refund' : pendingDurable ? 'durable' : savedCounter ? 'category'
    : g.decision.prepaid ? 'prepaid' : savedOneTimeExpense ? 'one_time_expense' : ACTION_BRANCH[g.decision_kind] ?? null
  const savedLabel = g.decision_label ?? (pendingDurable ? BRANCH_CN.durable : null)
  const dirty = entry.dirty
  const accepted = entry.acceptedEpoch === entry.epoch
  const approved = isApprovedPurpose(g)
  const automaticClassification = g.classified_projection || g.decision_kind === 'rule'
  const defaultClassification = options.has('category') &&
    (automaticClassification || (!suggestedDurable && g.decision_kind === 'unresolved' &&
      !g.decision.refund && !g.decision.repayment && !g.decision.transfer_account &&
      !g.decision.borrowing && !g.decision.external_purpose && !g.decision.prepaid && g.decision.durable == null))
  const branch = picked ?? decided ?? (defaultClassification ? 'category' : null)
  const readonly = approved || Boolean(g.covered_by) || g.decision_kind === 'covered'
  const editingDisabled =
    !active || pendingSave || entry.readbackMissing || Boolean(readError) || !actionsReady || readonly
  const accounts = actionsReady ? categoryGroups(g) : []
  const expenseAccounts = accounts.filter((group) => group.side === 'exp')
  const parentGroups = new Set(categoryDialog === 'interest'
    ? actions?.interest_accounts.map(row => row.cn_l1)
    : categoryDialog === 'exp' ? expenseAccounts.map(group => group.cn_l1) : [])
  const initialGroup = parentGroups.size === 1 ? [...parentGroups][0] : undefined
  const categoryExists = (account: string) =>
    accounts.some((group) => group.rows.some((candidate) => candidate.account === account))
  const sourceAccount = g.rule_classification?.account ?? row?.counter_account ?? ''
  const expenseSuggestion = suggestedDurable && g.rule_classification
    ? actions?.category_accounts.find(candidate => candidate.side === 'exp' && candidate.account === sourceAccount)
    : undefined
  const sourceCounter = counterAccounts.find(candidate => candidate.account === sourceAccount)
  const sourceLabel = confirmAllowed && sourceAccount === row?.counter_account ? row.counter_cn : ''
  const categoryValue = draft.account || (categoryExists(sourceAccount) || sourceCounter || sourceLabel ? sourceAccount : '')
  const categoryIsCounter = Boolean(counterAccounts.some(candidate => candidate.account === categoryValue))
  const categoryIsAuthorized = categoryIsCounter || categoryExists(categoryValue)
  const canConfirmOriginal = !draft.account && Boolean(sourceLabel)
  const externalAccountExists = (account: string) =>
    expenseAccounts.some((group) => group.rows.some((candidate) => candidate.account === account))
  const transferCandidates = actionsReady ? actions.transfer_accounts : []
  const transferExists = (account: string) =>
    transferCandidates.some((candidate) => candidate.account === account)
  const repaymentAccounts = actionsReady ? actions.repayment_accounts : []
  const interestAccounts = actionsReady ? actions.interest_accounts : []
  const refundCandidates = actionsReady ? actions.refund_accounts : []
  const borrowingCandidates = actionsReady ? actions.borrowing_accounts : []
  const ruleLearningAllowed = actions?.rule_learning?.allowed === true && !g.source_classified
  const ruleLearningReason = actions?.rule_learning?.reason ?? uiText('这笔交易不能创建分类规则。', 'You can’t create a rule from this transaction.')
  const pickCounterAccount = (account: string) => {
    if (editingDisabled || (!ruleLearningAllowed && entry.draft.add_rule?.length)) return
    update({ teach: false, kw: '', draft: { ...entry.draft, account, confirmed: null, add_rule: [] } })
  }
  const pickAccount = (account: string) => {
    if (counterAccounts.some(candidate => candidate.account === account)) pickCounterAccount(account)
    else if (categoryExists(account)) editDraft({ account, ...(entry.draft.confirmed ? { confirmed: null } : {}),
      add_rule: entry.draft.add_rule ?? [] })
  }
  const refundOpen =
    branch === 'refund' && actionsReady && actions.allowed.includes('refund') && !readonly
  const [refundLoading, setRefundLoading] = useState(false)
  const [refundError, setRefundError] = useState<string | null>(null)
  const [refundRequest, setRefundRequest] = useState(0)
  const requestGeneration = useRef(0)
  useEffect(() => {
    const generation = ++requestGeneration.current
    let active = true
    if (!refundOpen) {
      setRefundLoading(false)
      return () => {
        active = false
      }
    }
    setRefundLoading(true)
    setRefundError(null)
    void queueApi
      .refundCandidates(month, g.id)
      .then((data) => {
        if (!active || !mounted.current || generation !== requestGeneration.current) return
        if (data.month !== month || data.entry_id !== g.id)
          throw new ApiError(409, '退款资料可能已变化，请重新读取。')
        entry.refundData = data
        repaint((v) => v + 1)
      })
      .catch((error: unknown) => {
        if (active && mounted.current && generation === requestGeneration.current)
          setRefundError(publicErrorMessage(error, '暂时无法读取可关联的原支出，请重试。'))
      })
      .finally(() => {
        if (active && mounted.current && generation === requestGeneration.current)
          setRefundLoading(false)
      })
    return () => {
      active = false
    }
  }, [month, g.id, entry, refundOpen, refundRequest, queueRev])
  const repayment = draft.repayment ?? null
  const cardPayment = actions?.source_role === 'liability' && actions.direction === 'in' && actions.allowed.includes('asset_transfer')
  const repaymentLiabilityExists = (account: string) =>
    repaymentAccounts.some((candidate) => candidate.account === account)
  const interestAccountExists = (account: string) =>
    interestAccounts.some((candidate) => candidate.account === account)

  const cancelDraft = () => {
    setPartyDialogEpoch(null)
    setPartyFeedback(null)
    Object.assign(entry, newDraft(g, entry.epoch + 1), { refundData: entry.refundData })
    onEdit()
    repaint((v) => v + 1)
  }
  const pickBranch = (b: Branch) => {
    if (editingDisabled || b === branch) return
    if (!ruleLearningAllowed && draft.add_rule?.length) return
    const preserveLearning = b === 'category' && Boolean(draft.add_rule?.length)
    update({
      picked: b,
      teach: preserveLearning ? teach : false,
      kw: preserveLearning ? kw : '',
      rawResidual: null,
      rawPrepaidMonths: null
    })
    if (b === 'refund') update({ refundMode: 'linked' }, false)
    setCategoryFeedback(null)
    setPartyFeedback(null)
    setPartyDialogEpoch(null)
    const cleared: Decision = {
      ...draft,
      account: '',
      transfer_account: '',
      repayment: null,
      external_purpose: null,
      refund: null,
      borrowing: null,
      ...(draft.prepaid ? { prepaid: null } : {}),
      durable: null,
      durable_name: '',
      durable_life_months: null,
      durable_residual_rate: null,
      durable_method: null,
      confirmed: null,
      add_rule: preserveLearning ? draft.add_rule : []
    }
    if (b === 'category' && draft.prepaid?.expense_account &&
      expenseAccounts.some(group => group.rows.some(row => row.account === draft.prepaid?.expense_account))) {
      cleared.account = draft.prepaid.expense_account
    }
    if (b === 'one_time_expense') {
      cleared.durable = false
      if (expenseSuggestion) cleared.account = expenseSuggestion.account
    }
    if (b === 'durable') {
      cleared.durable = true
      cleared.durable_name = g.default_durable_name ?? ''
    }
    if (b === 'prepaid') {
      const expense = actions?.prepaid_accounts?.find(row => row.account === categoryValue)
      cleared.prepaid = { expense_account: expense?.account ?? '', start_month: g.date.slice(0, 7), months: 0 }
    }
    editDraft(cleared)
  }

  const ruleTarget = categoryValue
  const [ruleBlocked, setRuleBlocked] = useState(false)
  const sameLearning = equalValue(draft.add_rule, g.decision.add_rule) && draft.account === g.decision.account
  const supportedBranch = branch !== null && options.has(branch)
  const residualReady = entry.rawResidual === null || isResidualValid(entry.rawResidual)
  const branchReady =
    branch === 'durable'
      ? (draft.durable === true && (!durableIssue || durableIssue.code === 'missing_rate') &&
          Boolean(draft.durable_name?.trim()) && residualReady)
      : branch === 'prepaid'
      ? prepaidReady(draft.prepaid, g.date.slice(0, 7), actions?.prepaid_accounts ?? [])
      : branch === 'one_time_expense'
      ? draft.durable === false
      : branch === 'category'
        ? categoryIsAuthorized || canConfirmOriginal
        : branch === 'transfer'
          ? Boolean(draft.transfer_account && transferExists(draft.transfer_account))
          : branch === 'repayment'
            ? Boolean(
                repayment &&
                  repayment.liability_account &&
                  repaymentLiabilityExists(repayment.liability_account) &&
                  (repayment.mode === 'principal' ||
                    Boolean(
                      repayment.interest_account &&
                        interestAccountExists(repayment.interest_account)
                    )) &&
                  (repayment.mode !== 'mixed' ||
                    Boolean(repayment.principal.trim() && repayment.interest.trim()))
              )
            : branch === 'external'
              ? Boolean(
                  draft.external_purpose &&
                    draft.external_purpose.account &&
                    externalAccountExists(draft.external_purpose.account) &&
                    draft.external_purpose.note.trim()
                )
              : branch === 'refund'
                ? Boolean(
                    draft.refund?.note.trim() &&
                      (entry.refundMode === 'manual'
                        ? !draft.refund.original &&
                          refundCandidates.some((c) => c.account === draft.refund?.account)
                        : draft.refund.original &&
                          !refundLoading &&
                          !refundError &&
                          entry.refundData?.candidates.some(
                            (c) =>
                              c.selectable === true &&
                              sameOriginal(c.original, draft.refund?.original)
                          ))
                  )
                : branch === 'borrowing'
                  ? Boolean(
                      draft.borrowing?.note.trim() &&
                        borrowingCandidates.some(
                          (c) => c.account === draft.borrowing?.liability_account
                        )
                    )
                  : false
  const usesRules = branch === 'category' && !categoryIsCounter && (categoryIsAuthorized || !categoryValue)
  const decisionReady =
    !editingDisabled &&
    !remoteChanged &&
    supportedBranch &&
    (!draft.add_rule?.length || ruleLearningAllowed) &&
    branchReady &&
    (!usesRules || !teach || Boolean(ruleTarget && kw.trim() && (sameLearning || !ruleBlocked)))
  const canSave = decisionReady && dirty &&
    (branch !== 'category' || Boolean(draft.account || draft.confirmed)) && !accepted
  const needsAcknowledgment = branch === 'category' && !g.resolved && confirmAllowed && (categoryIsAuthorized || canConfirmOriginal) &&
    categoryValue === sourceAccount && !draft.confirmed
  const acknowledgment = { ...(categoryIsAuthorized ? { account: categoryValue } : {}), confirmed: true as const }
  const editorReady = canSave || (embeddedEditor && allowUnchanged && decisionReady)
  const readyListener = useRef(onReadyChange)
  readyListener.current = onReadyChange
  useEffect(() => {
    readyListener.current?.(editorReady)
  }, [editorReady])
  useEffect(() => () => readyListener.current?.(false), [])

  const saveDraft = async (action: 'save' | 'acknowledge' | 'declineAsset' = 'save') => {
    const acknowledge = action === 'acknowledge'
    if (embeddedEditor || !onDecide || savingDraft.current || remoteChanged || editingDisabled) return
    if (action === 'declineAsset' ? !askAssetFirst || !expenseSuggestion || entry.draft.durable !== false
      : !(acknowledge ? needsAcknowledgment && decisionReady : canSave)) return
    if (!equalValue(projection(g), entry.baseline)) {
      update({ conflict: true }, false)
      return
    }
    savingDraft.current = true
    try {
      const decision = acknowledge
        ? { ...entry.draft, ...acknowledgment }
        : { ...entry.draft }
      if (acknowledge) update({ draft: decision })
      const original = decision.refund?.original
      if (branch === 'refund' && entry.refundMode === 'linked' && original) {
        decision.refund = {
          original: {
            month: original.month,
            entry_id: original.entry_id,
            basis_revision: original.basis_revision
          },
          note: decision.refund!.note
        }
      }
      await onDecide(decision)
      if (mounted.current) repaint((v) => v + 1)
    } finally {
      savingDraft.current = false
    }
  }
  const acknowledgePurpose = () => {
    if (!needsAcknowledgment || !decisionReady) return
    if (embeddedEditor) editDraft(acknowledgment)
    else void saveDraft('acknowledge')
  }

  const fieldErr = (name: string) =>
    saveField === `${g.id}.${name}` || saveField === `decisions.${g.id}.${name}` ||
    decisionErrorField(saveField, g.id, embeddedEditor) === name ? saveErr : null

  const transfer = draft.transfer_account ?? ''
  const hasCategory = Boolean(draft.account)
  const savedAccount = g.decision.account
  const DecisionFields = embeddedEditor ? TransactionFormRow : 'div'
  const candidateName = (account: string) =>
    actions?.category_accounts.find(candidate => candidate.account === account)?.name ??
    (row?.counter_account === account ? row.counter_cn : undefined)
  const categoryName = draft.account
    ? counterAccount?.counter_label ?? counterAccount?.name ??
      (draft.account === savedAccount ? g.decision_account_cn : undefined) ??
      candidateName(draft.account) ?? cnOf(draft.account)
    : ''
  const separateFee = row?.cash_components?.some(part => part.purchase !== null && part.fee !== null)
  const savedCategory = automaticClassification || decided === 'category' ? savedAccount || sourceAccount : undefined
  const autoCategory = automaticClassification && savedCategory ? candidateName(savedCategory) : undefined
  const currentPurpose = g.resolved && !accepted && !remoteChanged ? autoCategory || decisionSummary(g, cnOf) : null
  const purposeLabel = !automaticClassification ? uiText("已保存", "Saved")
    : !autoCategory ? null : g.decision_kind === 'rule' ? uiText("规则自动分类", "Rule-based category") : uiText("自动分类", "Auto-categorized")
  const sourceAlreadyShown = currentPurpose && savedCategory === row?.counter_account &&
    (Boolean(autoCategory) || currentPurpose === row?.counter_cn)
  const changingCategory = currentPurpose && dirty && !correctionMode && branch === 'category' &&
    hasCategory && categoryValue !== savedCategory && categoryIsAuthorized

  const viewingLegacyDecision = g.decision_kind === 'legacy_liability_transfer' && picked === null
  const outcome = (() => {
    if (embeddedEditor || accepted || correctionMode) return null
    if (viewingLegacyDecision) return g.decision_label || decisionSummary(g, cnOf)
    if (transfer && g.decision_kind === 'legacy_liability_transfer') {
      return uiText('改为自有账户之间的划转', 'Change to a transfer between your accounts')
    }
    if (branch === 'repayment') {
      switch (repayment?.mode) {
        case 'principal': return uiText('本金减少欠款，不计费用。', 'Principal reduces debt without an expense.')
        case 'interest': return uiText('利息计入费用，不减少本金。', 'Interest is expensed without reducing principal.')
        case 'mixed': return uiText('本金减少欠款，利息计入费用。', 'Principal reduces debt and interest is expensed.')
      }
    }
    if (separateFee && (branch === 'durable' && draft.durable === true || branch === 'category' && counterAccount)) {
      return uiText('手续费单列。', 'Fees are recorded separately.')
    }
    return null
  })()

  const title = row ? transactionTitle(row, row.payee || row.display_narration || '交易') : '交易'
  const description = row?.display_narration?.trim()
  const original = row?.amount?.trim().match(/^([+-]?\d+(?:\.\d+)?)\s+([A-Z][A-Z0-9]+)$/)
  const showCashDetails = approved || !!row?.cash_components?.some(part => part.purchase != null || part.fee != null)
  const askAssetFirst = suggestedDurable && options.has('durable') && !embeddedEditor && !correctionMode &&
    !g.resolved && !g.identity_recheck && !readonly && !branch && !dirty && !accepted
  const declineAsset = () => {
    if (editingDisabled || remoteChanged || savingDraft.current) return
    if (!expenseSuggestion) {
      pickBranch('category')
      return
    }
    pickBranch('one_time_expense')
    void saveDraft('declineAsset')
  }
  const showInitialSave = !askAssetFirst && !g.resolved && !g.identity_recheck &&
    (branch === null || (branch === 'category' && !savedLabel && !automaticClassification))

  return (
    <div
      ref={cardRef}
      className={embeddedEditor ? 'py-2' : 'review-editor min-w-0'}
      data-queue-item={g.id}
      role="region"
      aria-label={`${month} 确认条目 ${g.id}`}
      tabIndex={-1}
      style={{ scrollMarginTop: 16 }}
    >
      {!embeddedEditor && <>
        <header className="review-transaction-heading">
          <h1 data-review-heading tabIndex={-1} className="m-0 text-stat font-bold leading-tight [overflow-wrap:anywhere]">{title}</h1>
          <div data-review-money role="region" aria-label={uiText("原币金额", "Original amount")} tabIndex={0}
            className="min-w-0 overflow-x-auto whitespace-nowrap focus-visible:outline-none focus-visible:ring-3 focus-visible:ring-bright">
            <TransactionMoney value={row} details={showCashDetails} fallback={original
              ? <Amount raw={original[1]} ccy={original[2]} size="stat" tone="cash" align="none" />
              : <span className="text-table tnum">{row?.amount ? formatSourceAmount(row.amount) : '—'}</span>} />
          </div>
          {description && description !== title && <p className="col-span-2 m-0 text-sm text-ink-2 [overflow-wrap:anywhere]">
            {description}
          </p>}
          <div className="col-span-2 flex flex-wrap gap-x-4 gap-y-1 text-min text-ink-3">
            <time dateTime={g.date} className="tnum">{g.date}</time>
            {row?.account_cn && <span className="[overflow-wrap:anywhere]">{row.account_cn}</span>}
          </div>
        </header>
        {progress && <p data-review-pending-count className="m-0 mt-3 text-min text-forest" aria-live="polite">{progress(dirty && !accepted && !pendingSave)}</p>}
        {currentPurpose && !approved && <p data-review-purpose className="m-0 mt-2 flex flex-wrap gap-x-3 gap-y-1 text-sm text-ink-2 [overflow-wrap:anywhere]">
          <span>{purposeLabel && <>{purposeLabel} </>}{currentPurpose}</span>
          {changingCategory && <span className="text-ink">{pendingSave ? uiText("保存中", "Saving") : uiText("待保存", "Unsaved")} {categoryName}</span>}
        </p>}
        {g.rows.length > 0 && <details className="mt-3 text-min text-ink-3" open={approved || g.rows.length > 1 || undefined}>
          <summary className="w-fit cursor-pointer">{uiText("查看账单明细", "View statement details")}</summary>
          {g.merge && <p className="m-0 mt-2">
            {approved ? uiText("账单来源", "Statement source") : mergeRoundWhy(g.merge.round)}
            <span className="ml-2 inline-flex flex-wrap gap-x-3 gap-y-1">
              {g.merge.sources.map(source => <span key={source} className="[overflow-wrap:anywhere]">{source}</span>)}
            </span>
          </p>}
          {g.rows.map((r, index) => <EvidenceRow key={r.row_key} r={r} hideAmount={index === 0}
            history={approved && index === 0 ? g.historical_decision : undefined}
            purpose={approved && index === 0 ? g.approved_purpose : undefined} />)}
        </details>}
      </>}
      {!approved && g.reconfirm && <div data-reconfirm className="mt-3">
        <Banner tone="warn">{reconfirmCn(g.reconfirm.prev)}</Banner>
      </div>}
      <div className={embeddedEditor ? 'mt-2' : 'mt-5'}>
        {g.duplicate_count > 1 && (
          <p className="mt-0 mb-2 text-tiny leading-notes text-ink-3">
            {uiText("同时应用于同日、同商户、同金额的", "Applies to transactions with the same date, merchant and amount ")} {g.duplicate_count} {uiText("笔。", "transactions.")}
          </p>
        )}

        {approved ? (
          <ApprovedPurposeDetails
            value={g.approved_purpose}
            issue={g.decision_issue?.detail}
            onRetry={() => {
              void onReloadQueue()
            }}
          />
        ) : (
          <>
            {!embeddedEditor && !g.resolved && !g.identity_recheck && (
              <h2 className={askAssetFirst ? 'm-0 text-body font-bold' : 'sr-only'}>
                {askAssetFirst ? uiText("这笔支出是固定资产吗？", "Is this purchase a fixed asset?") : uiText("交易用途", "Transaction purpose")}
              </h2>
            )}

            <form
              id={formSubmit?.id}
              {...enterSubmits(
                formSubmit?.submit ??
                  (() => {
                    void saveDraft()
                  }),
                formSubmit ? formSubmit.blocked : !canSave || needsAcknowledgment || localSave === 'saving'
              )}
              onKeyDownCapture={(event) => {
                if (
                  !formSubmit &&
                  branch === 'refund' &&
                  entry.refundMode === 'linked' &&
                  event.key === 'Enter' &&
                  event.target instanceof HTMLInputElement &&
                  event.target.type !== 'radio'
                )
                  event.preventDefault()
              }}
              className="mt-3 max-w-xl"
            >
              <TransactionForm>
                {!embeddedEditor && !(suggestedDurable && options.has('durable')) && !sourceAlreadyShown && row?.counter_cn && (branch !== 'category' || categoryValue !== row.counter_account) && (
                  <p className="mb-2 mt-0 text-tiny leading-notes text-ink-3">
                    {g.source_classified || savedCounter || savedCategory || accepted ? uiText("来源分类", "Source category") : uiText("目前分类", "Current category")}：{row.counter_cn}
                  </p>
                )}
                <DecisionFields className={embeddedEditor ? undefined : 'min-w-0 space-y-3'}>
                  {readonly ? (
                    <div data-readonly-decision>
                      <p>{g.decision_label}</p>
                      {g.covered_by &&
                        (groupExists?.(g.covered_by.group_id) ? (
                          <Button
                            type="button"
                            variant="outline"
                            onClick={() => onViewGroup?.(g.covered_by!.group_id)}
                          >
                            {uiText("查看主项", "View primary transaction")}
                          </Button>
                        ) : (
                          <p>{uiText("主项「", "Primary transaction “")}{g.covered_by.group_id}{uiText("」已不在当前队列中。", "” is no longer in the queue.")}</p>
                        ))}
                    </div>
                  ) : !actionsReady || options.size === 0 ? (
                    <div className="flex items-center gap-2">
                      <Banner tone="warn">{uiText("无法读取记账方式。", "Could not load posting methods.")}</Banner>
                      <Button
                        type="button"
                        size="sm"
                        variant="outline"
                        onClick={() => {
                          void onReloadQueue()
                        }}
                      >
                        {uiText("重试读取", "Retry")}
                      </Button>
                    </div>
                  ) : askAssetFirst ? (
                    <div className="space-y-2" data-branch-pills data-asset-question>
                      <div className="flex flex-wrap gap-2">
                        <Button type="button" size="sm" variant="outline" data-choice-value="durable"
                          disabled={editingDisabled || remoteChanged} onClick={() => pickBranch('durable')}>
                          {uiText("是，登记固定资产", "Yes, register an asset")}
                        </Button>
                        <Button type="button" size="sm" variant="outline" data-choice-value="one_time_expense"
                          className="h-auto min-h-7 max-w-full whitespace-normal py-1 [overflow-wrap:anywhere]"
                          disabled={editingDisabled || remoteChanged} onClick={declineAsset}>
                          {expenseSuggestion
                            ? uiText(`保存为「${expenseSuggestion.name}」`, `Save as “${expenseSuggestion.name}”`)
                            : uiText("不是，选择支出类别", "No, choose an expense category")}
                        </Button>
                        {options.has('prepaid') && <Button type="button" size="sm" variant="ghost" data-choice-value="prepaid"
                          disabled={editingDisabled || remoteChanged} onClick={() => pickBranch('prepaid')}>
                          {uiText("按月分摊", "Spread over months")}
                        </Button>}
                        {expenseSuggestion && <Button type="button" size="sm" variant="ghost" data-choice-value="category"
                          disabled={editingDisabled || remoteChanged} onClick={() => pickBranch('category')}>
                          {uiText("另选用途", "Choose another purpose")}
                        </Button>}
                      </div>
                    </div>
                  ) : (
                    <BranchPills
                      options={[...options]}
                      cardPayment={cardPayment}
                      direction={actions.direction}
                      currentExpense={!embeddedEditor && !suggestedDurable && actions.direction === 'out' &&
                        actions.category_sides.length === 1 && actions.category_sides[0] === 'exp' &&
                        options.has('prepaid') && !categoryIsCounter}
                      suggestDurable={suggestedDurable}
                      expenseSuggestion={expenseSuggestion?.name}
                      compact={embeddedEditor}
                      categoryLabel={
                        actions.category_sides.length === 1
                          ? actions.category_sides[0] === 'inc'
                            ? '收入类别'
                            : '支出类别'
                          : '收支类别'
                      }
                      value={branch}
                      onPick={pickBranch}
                      disabled={editingDisabled}
                    />
                  )}
                  {!readonly && branch === 'category' && supportedBranch && (
                    <CategoryBranch actions={actions} vocab={vocab} accounts={accounts} value={categoryValue}
                      currentLabel={canConfirmOriginal ? sourceLabel : currentCategoryName ?? g.decision_account_cn}
                      disabled={editingDisabled} error={fieldErr('account') ?? undefined}
                      onSearchChange={setCategorySearch} onPick={pickAccount} onCreate={openCategory} />
                  )}
                </DecisionFields>
                {!readonly && branch === 'category' && accounts.length === 0 && counterAccounts.length === 0 && (
                  <p className="m-0 text-min text-ink-3">{uiText("没有找到可用科目。", "No eligible accounts.")}</p>
                )}

                {!askAssetFirst && g.rule_classification && (
                  <p className="text-tiny text-ink-3">
                    {uiText(`匹配关键词：${g.rule_classification.keyword}`, `Matched keyword: ${g.rule_classification.keyword}`)}
                  </p>
                )}
                {(g.decision_warnings ?? []).map((warning, index) => (
                  <div key={`${warning.code}:${index}`} data-decision-warning={warning.code}>
                    <Banner tone="warn">{warning.detail}</Banner>
                  </div>
                ))}
                {!askAssetFirst && !ruleLearningAllowed && !embeddedEditor && (!g.source_classified || Boolean(draft.add_rule?.length) || !g.resolved) && (
                  <div data-rule-learning-blocked>
                    <p className="text-tiny text-ink-3">{g.source_classified ? uiText("保存只修改这笔交易。", "Changes apply only to this transaction.") : ruleLearningReason}</p>
                    {!!draft.add_rule?.length && (
                      <>
                        <p className="text-tiny text-ink-3">
                          {uiText("请先停用原关键词规则，再保存修改。", "Disable the current keyword rule before saving.")}
                        </p>
                        <Button
                          type="button"
                          variant="outline"
                          disabled={editingDisabled}
                          onClick={() =>
                            update({
                              teach: false,
                              kw: '',
                              draft: { ...entry.draft, add_rule: [] }
                            })
                          }
                        >
                          {uiText("停止本笔学习", "Stop learning from this transaction")}
                        </Button>
                      </>
                    )}
                  </div>
                )}
                {g.decision_issue?.detail && (!embeddedEditor || !dirty) &&
                  !(branch === 'refund' && g.decision_issue.detail === g.saved_original?.issue?.detail) &&
                  !(branch === 'prepaid' && !dirty && g.decision_issue.detail === actions?.prepaid_issue?.detail) &&
                  !(pendingDurable && branch === 'durable' && g.decision_issue.code === 'missing_rate') && (
                  <Banner tone="warn">
                    {g.decision_issue.code === 'currency_mismatch' &&
                    g.decision_issue.field === 'account' ? (
                      `原类别${currentCategoryName ? '「' + currentCategoryName + '」' : ''}不支持修改后的币种，请重新选择。`
                    ) : (
                      <>{uiText("原记录：", "Original: ")}{g.decision_issue.detail}</>
                    )}
                  </Banner>
                )}
                {g.decision_kind === 'legacy_liability_transfer' && (
                  <Banner tone="warn">
                    {g.decision_label ||
                      `旧版负债决定${g.transfer_account_cn ? `（${g.transfer_account_cn}）` : ''}`}
                  </Banner>
                )}
                {savedLabel && (embeddedEditor || !currentPurpose) && !dirty && !pendingRefund && g.decision_kind !== 'legacy_liability_transfer' && (
                  <p className="mb-2 mt-0 text-tiny leading-notes text-ink-3">
                    {automaticClassification ? uiText("当前自动归类", "Automatic category") : uiText("当前已保存", "Saved selection")}：{savedLabel}
                  </p>
                )}
                {categoryFeedback && <Banner tone="bad">{categoryFeedback}</Banner>}
                {branch === 'category' && savedCounter && !counterAccount && draft.account && (
                  <p className="m-0 text-min text-ink-3">
                    {uiText("原往来科目", "Original counterparty account")}{g.decision_account_cn ? `「${g.decision_account_cn}」` : ''}{uiText("当前不可选。", "Currently unavailable.")}
                  </p>
                )}
                {!embeddedEditor && branch === 'category' && savedCounter && g.resolved && savedAccount && !dirty && !editingDisabled && (
                  <Button type="button" variant="outline" size="compact"
                    onClick={() => navigate(`${BASE}/books/account-balances?${new URLSearchParams({ account: savedAccount, month })}`)}>
                    {uiText("查看此科目余额", "View account balance")}
                  </Button>
                )}

                {!readonly && branch === 'durable' && (
                  <DurableBranch
                    group={g}
                    month={month}
                    queueRev={queueRev}
                    projection={durableProjection}
                    decision={draft}
                    onDecide={editDraft}
                    disabled={editingDisabled}
                    nameError={fieldErr('durable_name') ?? undefined}
                    rawResidual={entry.rawResidual}
                    onResidual={(rawResidual) => {
                      if (editingDisabled) return
                      update({
                        rawResidual,
                        draft: isResidualValid(rawResidual)
                          ? { ...entry.draft, durable_residual_rate: Number(rawResidual) / 100 }
                          : entry.draft
                      })
                    }}
                  />
                )}

                {!readonly && branch === 'prepaid' && draft.prepaid && (
                  <PrepaidBranch minimumMonth={g.date.slice(0, 7)}
                    source={{ kind: 'bill', month, entryId: g.id, revision: queueRev, projection: durableProjection }}
                    accounts={actions?.prepaid_accounts ?? []} value={draft.prepaid}
                    issue={actions?.prepaid_issue} saved={equalValue(draft.prepaid, g.decision.prepaid)}
                    preview={equalValue(draft.prepaid, g.decision.prepaid) ? g.prepaid_preview : null}
                    separateFee={separateFee} disabled={editingDisabled || !supportedBranch}
                    rawMonths={entry.rawPrepaidMonths} fieldError={field => fieldErr(`prepaid.${field}`)}
                    onChange={prepaid => editDraft({ prepaid })}
                    onMonths={rawPrepaidMonths => {
                      if (editingDisabled || !entry.draft.prepaid) return
                      const months = /^\d+$/.test(rawPrepaidMonths) ? Number(rawPrepaidMonths) : 0
                      update({ rawPrepaidMonths, draft: { ...entry.draft, prepaid: { ...entry.draft.prepaid, months } } })
                    }} />
                )}

                {!readonly && branch === 'transfer' && <TransferBranch value={transfer} cardPayment={cardPayment} savedAccount={g.decision.transfer_account} candidates={transferCandidates} evidence={g.transfer_evidence} currency={actions?.currency ?? undefined} direction={actions?.direction} sourceAccount={actions?.source_account} accepted={accepted} disabled={editingDisabled} error={fieldErr('transfer_account') ?? undefined} onPick={account => editDraft({ transfer_account: account })}/>}

                {!readonly && branch === 'repayment' && <RepaymentBranch value={repayment} candidates={g.transfer_evidence?.candidates} actions={actions} disabled={editingDisabled} fieldError={field => fieldErr(`repayment.${field}`)} onChange={value => editDraft({ repayment: value })} onAddInterest={() => openCategory('interest')}/>}

                {branch === 'refund' && <RefundBranch value={draft.refund} savedDecision={g.decision.refund} savedOriginal={g.saved_original} mode={entry.refundMode} data={entry.refundData} readonly={!refundOpen} disabled={editingDisabled} loading={refundLoading} error={refundError} accepted={accepted} readbackMissing={entry.readbackMissing} refundAccountName={row?.account_cn ?? null} fieldErr={fieldErr} onRetry={() => setRefundRequest(value => value + 1)} onChange={refund => editDraft({ refund })} onModeChange={refundMode => update({ refundMode, draft: { ...draft, refund: { account: '', note: draft.refund?.note ?? '' } } })} onReloadQueue={onReloadQueue}/>}
                {!readonly && branch === 'refund' && entry.refundMode === 'manual' && <RefundDeclaration candidates={refundCandidates} value={draft.refund} disabled={editingDisabled} fieldError={field => fieldErr(`refund.${field}`)} onChange={refund => editDraft({ refund })}/>}
                {!readonly && branch === 'borrowing' && <BorrowingBranch candidates={borrowingCandidates} value={draft.borrowing} disabled={editingDisabled} fieldError={field => fieldErr(`borrowing.${field}`)} onChange={borrowing => editDraft({ borrowing })} onCreate={actions.can_create_party_liability ? () => { setPartyDialogEpoch(entry.epoch); setPartyFeedback(null) } : undefined}/>}
                {partyFeedback && (
                  <p role="status" className="text-tiny text-ink-3">
                    {partyFeedback}
                  </p>
                )}

                {!readonly && branch === 'external' && <ExternalBranch value={draft.external_purpose} expenseAccounts={expenseAccounts} disabled={editingDisabled} fieldError={field => fieldErr(`external_purpose.${field}`)} onChange={external_purpose => editDraft({ external_purpose })}/>}

                {!readonly && usesRules && (!g.source_classified || Boolean(draft.add_rule?.length)) && <RuleLearningFields onBlocked={setRuleBlocked} alreadySaved={sameLearning} teach={teach} keyword={kw} ruleTarget={ruleTarget} allowed={ruleLearningAllowed} disabled={editingDisabled} error={fieldErr('add_rule')} month={month} groupId={g.id} queueRev={queueRev}
                  onToggle={enabled => {
                    const keyword = enabled ? (keywordEdited.current || kw ? kw : firstSuggestedKeyword(row ?? {}, row?.payee || row?.narration || '')) : kw
                    update({ teach: enabled, kw: keyword, draft: { ...entry.draft, ...(ruleTarget ? { account: ruleTarget } : {}),
                      add_rule: enabled && keyword ? [keyword] : [] } })
                  }}
                  onKeyword={keyword => {
                    keywordEdited.current = true
                    update({ kw: keyword, draft: { ...entry.draft, ...(ruleTarget ? { account: ruleTarget } : {}),
                      add_rule: keyword.trim() ? [keyword.trim()] : [] } })
                  }}/>}

                {outcome && (
                  <p
                    data-decision-outcome={outcome}
                    className="mt-3.5 mb-0 text-tiny leading-notes text-ink-3"
                  >
                    {outcome}
                  </p>
                )}

                {remoteChanged && (
                  <div className="mt-3" data-draft-conflict>
                    <Banner tone="warn">
                      {uiText("决定或规则分类已变更，最新结果为", "Updated decision or rule category")}{decisionSummary(g, cnOf) || uiText("待确认", "Needs confirmation")}
                      {uiText("。草稿已保留，请核对。", ". Your draft is available for review.")}
                      <Button type="button" variant="outline" onClick={cancelDraft}>
                        {uiText("采用最新决定", "Use latest decision")}
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        onClick={() => update({ baseline: projection(g), conflict: false })}
                      >
                        {uiText("已核对，继续草稿", "Keep editing draft")}
                      </Button>
                    </Banner>
                  </div>
                )}

                {branch === 'repayment' && fieldErr('repayment') && (
                  <div className="mt-3" data-decision-error="repayment">
                    <Banner tone="bad">{fieldErr('repayment')}</Banner>
                  </div>
                )}
                {branch === 'external' && fieldErr('external_purpose') && (
                  <div className="mt-3" data-decision-error="external_purpose">
                    <Banner tone="bad">{fieldErr('external_purpose')}</Banner>
                  </div>
                )}

                {saveErr && !fieldErr('repayment') && !fieldErr('external_purpose') && (
                  <div className="mt-3" data-current-save-error>
                    <Banner tone={saveTone}>{saveErr}</Banner>
                  </div>
                )}
                {((!embeddedEditor && (dirty || showInitialSave)) || needsAcknowledgment) && !readonly && (
                  <div className="mt-3 flex flex-wrap items-center gap-2" data-draft-actions={dirty ? '' : undefined}>
                    {needsAcknowledgment ? (
                      <Button type="button" data-acknowledge-purpose disabled={!decisionReady} onClick={acknowledgePurpose}>
                        {uiText("确认此用途", "Confirm purpose")}
                      </Button>
                    ) : <Button
                      type="submit"
                      disabled={!canSave || localSave === 'saving'}
                      loading={localSave === 'saving'}
                      className="disabled:bg-bg-neutral disabled:text-ink-3"
                    >
                      {correctionMode
                        ? uiText("保存更正草稿", "Save correction draft")
                        : branch === 'refund' && entry.refundMode === 'linked'
                          ? uiText("确认关联", "Confirm match")
                          : branch === 'prepaid'
                            ? uiText("确认按月分摊", "Save monthly allocation")
                          : uiText("保存确认", "Save decision")}
                    </Button>}
                    {!embeddedEditor && dirty && <Button
                      type="button"
                      variant="outline"
                      disabled={localSave === 'saving' || accepted}
                      onClick={cancelDraft}
                    >
                      {uiText("取消修改", "Cancel edits")}
                    </Button>}
                  </div>
                )}
                {formTail && <div className="mt-4">{formTail}</div>}
              </TransactionForm>
            </form>
          </>
        )}

        {!approved && partyDialogEpoch !== null && (
          <NewPartyLiabilityDialog
            onClose={() => setPartyDialogEpoch(null)}
            isCurrent={() => mounted.current && entry.epoch === partyDialogEpoch}
            onCreated={async (created) => {
              const fresh = await onReloadQueue()
              const current = fresh?.groups.find((item) => item.id === g.id)
              const message = !fresh
                ? '账户已创建，刷新后请选择账户。'
                : current?.actions.borrowing_accounts.some((c) => c.account === created.account)
                  ? '账户已创建，返回后选中账户并保存借入。'
                  : '账户已创建，尚未出现在本笔借入候选中。请核对账户设置。'
              if (mounted.current && entry.epoch === partyDialogEpoch) setPartyFeedback(message)
              return message
            }}
          />
        )}
        {!approved && (vocab || categoryDialog === 'counter') && (
          <NewCategoryDialog
            side={categoryDialog === 'counter' || categoryDialog === 'inc' ? categoryDialog
              : categoryDialog === 'both' ? null : 'exp'}
            allowedSides={categoryDialog === 'both' ? actions.category_sides : undefined}
            vocab={vocab}
            open={categoryDialog !== null}
            returnFocus={categoryReturnFocus}
            onOpenChange={(open) => {
              if (!open) setCategoryDialog(null)
            }}
            initialName={categoryInitialName}
            initialL1={initialGroup}
            onCreated={(created: AccountCreated) => {
              const createdFor = categoryDialog
              const cardId = g.id
              const epoch = categoryEpoch.current
              const maySelectForDraft = () =>
                mounted.current && g.id === cardId && entry.epoch === epoch
              void (async () => {
                if (!maySelectForDraft()) return
                setCategoryFeedback(null)
                const freshAccounts = await reloadAccounts()
                const fresh = await onReloadQueue()
                if (!maySelectForDraft()) return
                const current = fresh?.groups.find((item) => item.id === cardId)
                if (!current || (!freshAccounts && createdFor !== 'counter')) {
                  setCategoryFeedback('科目已创建，请刷新列表。')
                  return
                }
                if (createdFor === 'interest') {
                  if (
                    !current.actions.interest_accounts.some((c) => c.account === created.account)
                  ) {
                    setCategoryFeedback('新类别尚未出现在利息候选中。')
                    return
                  }
                  const currentRepayment = entry.draft.repayment
                  if (!currentRepayment || currentRepayment.mode === 'principal') return
                  editDraft({
                    repayment: { ...currentRepayment, interest_account: created.account }
                  })
                } else if (createdFor === 'counter') {
                  if (current.actions.counter_accounts?.some((candidate) => candidate.account === created.account))
                    pickCounterAccount(created.account)
                  else setCategoryFeedback('新往来科目暂不可选。')
                } else if (
                  current.actions.category_accounts.some(
                    (c) => c.account === created.account && c.side === created.side
                  )
                ) {
                  editDraft({ account: created.account, confirmed: null })
                } else setCategoryFeedback('新类别暂不可选。')
              })()
            }}
          />
        )}
        {!embeddedEditor &&
          (approved
            ? Boolean(g.approved_purpose?.source_valid && g.resolved)
            : !pendingRefund && !(g.identity_recheck && !g.resolved) &&
                (g.resolved || localSave === 'saved') && !dirty && !remoteChanged) &&
          !readError && (
            <div className="mt-3 flex flex-wrap items-center gap-2 empty:hidden" data-draft-saved>
              {localSave === 'saved' && (!currentPurpose || automaticClassification) && <span className="text-min text-ink-3">{uiText("已保存", "Saved")}</span>}
              {nextLabel && <Button variant="outline" disabled={nextDisabled} onClick={onNext}>
                {nextLabel}
              </Button>}
            </div>
          )}

        {!embeddedEditor &&
          g.resolved &&
          !automaticClassification &&
          !readonly &&
          (asking ? (
            <div className="mt-3 flex flex-wrap items-center gap-2.5 rounded-input bg-warn-bg px-3.5 py-2.5 text-sm text-warn">
              <span>{UNDO_DECISION_CONFIRM}</span>
              <Button
                size="sm"
                variant="danger-solid"
                disabled={pendingSave || Boolean(readError)}
                onClick={() => {
                  setAsking(false)
                  onUndo?.()
                }}
              >
                {uiText("确认撤销", "Confirm reversal")}
              </Button>
              <Button size="sm" variant="outline" onClick={() => setAsking(false)}>
                {uiText("取消", "Cancel")}
              </Button>
            </div>
          ) : (
            <div className="mt-3">
              <Button
                size="sm"
                variant="danger"
                disabled={pendingSave || Boolean(readError)}
                onClick={() => setAsking(true)}
              >
                {UNDO_DECISION_CTA}
              </Button>
            </div>
          ))}
      </div>
    </div>
  )
}

