import type { CommunityFormat, N26StatementSummary, StatementProduct, StatementSummary } from './sourceTypes'

import type { ExtractionOutcome, SourceCompleteness } from './sourceTypes'

export type Stage = 'extract' | 'apply' | 'close' | 'book' | 'all'
export type TaskStage = Stage | 'correction_preview' | 'correction_execute' | 'correction_recover'
type MonthState =
  | 'empty' | 'collecting' | 'extracted' | 'reviewed' | 'applied' | 'closed'

export interface NextAction {

  stage: Stage | null
  label: string
  enabled: boolean
  reason: string | null

  goto: 'upload' | 'month' | 'review' | 'statements' | 'corrections'

  href?: string
}

interface FirstCloseHint {
  is_first_close: boolean

  durables_count: number

  has_opening: boolean
}

interface StaleExtract {
  flag: boolean
  why: '账单有变动' | 'AlipayHK 核对依据有变动' | '钱包辅助描述依据有变动' | '辅助核对依据有变动' | '识别程序已更新' | '识别版本依据不完整' | null

  basis: 'snapshot' | 'sequence' | 'none' | 'absent'

  changes: { added: string[]; removed: string[]; replaced: string[] }
}

interface StaleApply {
  flag: boolean
  why: '上次入账未完成' | '识别结果有更新' | '确认有改动' | '有改判待生效' | null

  basis: 'incomplete' | 'stamp' | 'mtime' | null
}

interface StaleClose {
  flag: boolean
  why: '会计政策已变更' | '账本已变动' | null
}

interface MonthStale {
  extract: StaleExtract
  apply: StaleApply
  close: StaleClose
}

interface ReconcileSummary {

  kept: number

  invalidated: number

  new: number

  retired: number
}

export type MonthStep = 1 | 2 | 3
export interface MonthWorkflowAction {
  id: string; label: string; stage: 'extract' | 'apply' | 'close' | null
  href: string | null; enabled: boolean; blocker_ids: string[]
}
export interface WorkflowReviewTarget {
  group_id: string
  label: string
  detail: string
  href: string
}
export interface MonthWorkflow {
  version: 1; recommended_step: MonthStep; label: string
  financial: { has_posted: boolean; has_issued: boolean; posting_current: boolean; issued_archive?: string | null }
  inputs: { source_revision: string; pending_source_ids: string[]; failed_source_ids: string[]; default_source_ids: string[] }
  steps: { step: MonthStep; label: string; status: 'pending' | 'ready' | 'done' | 'outdated' | 'blocked'; summary: string; href: string; viewable: boolean; primary_action: string | null }[]
  actions: MonthWorkflowAction[]
  blockers: { id: string; code: string; detail: string; source_ids: string[]; blocks: string[]; href: string | null; action: string | null; targets: { source_id: string; label: string; action: string; href: string; detail?: string }[]; review_targets?: WorkflowReviewTarget[] }[]
  source_advisory?: { detail: string; sources: { code: string; source_id: string; label: string; detail: string }[] } | null
}

export interface MonthStatus {
  account_reconciliation?: import('./reconciliation').Report
  workflow: MonthWorkflow
  source_completeness?: SourceCompleteness
  period: import('./periodTypes').PeriodEligibility | null
  correction_notices?: import('./contracts/correctionNotice').CorrectionNotice[]
  month: string
  state: MonthState
  counts: { files: number; items: number; unresolved: number; pending_balances: number; pending_valuation?: number }

  flags: {
    blocked_manual: boolean
    /** @deprecated 使用 stale.apply */
    stale_queue: boolean
    /** @deprecated 使用 stale 三元组 */
    stale_reports: boolean
    /** @deprecated 使用各步骤的 stale.*.why */
    stale_reason: '有新账单未入账' | '会计政策已变更' | '账本已变动' | null
  }

  stale: MonthStale

  reconcile: ReconcileSummary | null
  files: string[]
  pending_balances: string[]
  first_close_hint: FirstCloseHint | null
  next_action: NextAction
}

export interface RunMeta extends ExtractionOutcome {
  run_id: string
  month: string
  stage: TaskStage
  correction_id?: string | null
  phase?: string | null
  started: number
  finished: number | null
  exit_code: number | null
  running: boolean
  cancelled: boolean
  cancellable: boolean
}

export interface MonthDetail extends MonthStatus { hint_scope?: string; runs: RunMeta[]; active_run: RunMeta | null }

export interface RunReceipt extends ExtractionOutcome {
  run_id: string
  running: boolean
  exit_code: number | null
  cancelled: boolean
}

type Reason = 'uncategorized' | 'durable-confirm' | 'confirm'

export type QueueDirection = 'in' | 'out' | 'zero' | 'unknown'
type QueueSourceRole = 'asset' | 'liability' | 'other'
type QueueAction =
  | 'category' | 'asset_transfer' | 'repayment' | 'external_purpose'
  | 'confirm' | 'durable' | 'refund' | 'borrowing' | 'prepaid'

interface QueueAccountCandidate {
  account: string
  name: string
  currencies: string[]
}

interface QueueInterestAccountCandidate {
  account: string
  name: string
  cn_l1: string
}

export interface QueueActions {
  rule_learning?: { allowed: boolean; reason: string | null }
  durable_issue?: DecisionIssue | null
  prepaid_issue?: DecisionIssue | null
  prepaid_accounts?: QueueNamedAccount[]
  direction: QueueDirection
  source_account: string | null
  source_role: QueueSourceRole | null
  currency: string | null
  amount: string | null
  allowed: QueueAction[]
  transfer_accounts: QueueAccountCandidate[]
  repayment_accounts: QueueAccountCandidate[]
  interest_accounts: QueueInterestAccountCandidate[]
  category_sides: ('exp' | 'inc')[]
  category_accounts: QueueCategoryAccount[]
  can_create_category: boolean
  can_create_party_liability: boolean
  refund_accounts: QueueNamedAccount[]
  borrowing_accounts: QueueNamedAccount[]
  counter_accounts?: (QueueNamedAccount & CounterAccountDisplay)[]
  can_create_counter_account?: boolean
}

export interface QueueNamedAccount extends QueueAccountCandidate {
  cn_l1: string
  root: string
}

export interface CounterAccountDisplay {
  kind?: 'counter'
  counter_origin?: 'unified' | 'receivable' | 'payable'
  counter_label?: string
}

export interface PartyLiabilityCreated {
  account: string
  name: string
  cn_l1: string
  currencies: string[]
  mode: 'written' | 'snippet'
  created: boolean
  snippet?: string
}

interface QueueCategoryAccount {
  account: string
  name: string
  cn_l1: string
  root: string
  currencies: string[]
  side: 'exp' | 'inc'
}

interface RuleClassification {
  origin: 'saved_decision' | 'persisted_rule'
  source_id: string | null
  account: string
  keyword: string
  priority: number
}

export interface RuleEffect extends RuleClassification {
  id: string
  status: 'rule_classified'
}

type DecisionKind =
  | 'unresolved' | 'category' | 'asset_transfer' | 'repayment'
  | 'external_purpose' | 'confirmed' | 'durable' | 'legacy_liability_transfer' | 'rule' | 'covered'
  | 'refund' | 'borrowing' | 'prepaid' | 'approved_financial_fact'

interface DecisionIssue {
  code: string
  field: string
  detail: string
}

export type TransferEvidenceState =
  | 'unselected' | 'user_declared' | 'suggested' | 'ambiguous' | 'paired'

export interface CardRepaymentCandidate {
  id: string
  account: string
  date: string
  amount: string
  currency: string
  row: number | null
  description: string
}

interface TransferEvidence {
  candidates?: CardRepaymentCandidate[]
  state: TransferEvidenceState
  counterpart_present: boolean
  suggested_account: string | null
  detail: string | null
}

export interface Counterparty {
  name: string | null
  bank: string | null
  account_tail: string | null
}

type DescriptionEvidenceKind = 'source' | 'wechat_bill' | 'wechat_hk_shot' | 'alipay_bill'
type DescriptionEvidenceMatch = 'source' | 'unique' | 'unmatched' | 'ambiguous' | 'group_equivalent'

export interface EvidenceSource {
  file: string
  line: number | null
  row_context?: object
  serial?: string
}
interface BankGroupMember {
  member_id: string
  group_id: string | null
  date: string
  amount: string
  currency: string
  account: string
  account_cn: string | null
  merchant: string
  narration: string
  source: EvidenceSource | null
}
interface WalletGroupMember {
  member_id: string
  date: string
  time: string
  amount: string
  currency: string
  merchant: string
  narration: string
  account: string | null

  account_cn?: string | null
  type: string
  refs: string[]
  source: EvidenceSource | null
}
export interface PaymentEvidenceGroup {
  id: string
  source: string
  match: 'group_equivalent'
  level: 'set'
  assignment: 'stable_display'
  unique: false
  detail: string
  bank_members: BankGroupMember[]
  wallet_members: WalletGroupMember[]
  selected_wallet_member_id?: string
}

export interface DescriptionEvidence {
  primary_kind?: 'bank' | 'wallet'
  kind: DescriptionEvidenceKind
  sources: string[]
  match: DescriptionEvidenceMatch
  group?: PaymentEvidenceGroup | null
}

export interface RepaymentBreakdown {
  mode: 'principal' | 'interest' | 'mixed'
  principal: string
  interest: string
  currency: string
  liability_account: string
}

export type RepaymentDecision = { card_entry_id?: string } & (
  | { mode: 'principal'; liability_account: string }
  | { mode: 'interest'; liability_account: string; interest_account: string }
  | {
      mode: 'mixed'
      liability_account: string
      principal: string
      interest: string
      interest_account: string
    }
)

export interface ExternalPurposeDecision {
  account: string
  note: string
}

export interface RefundOriginalRef {
  month: string
  entry_id: string
  basis_revision: string
}

export interface RefundOriginalCandidate {
  original: RefundOriginalRef
  source_state: 'queue' | 'posted' | 'as_issued'
  archive: string | null
  date: string
  payee: string
  narration: string
  account: string
  account_cn: string
  amount: string
  currency: string
  original_amount: string | null
  original_currency: string | null
  category: string | null
  category_cn: string | null
  refunded_amount: string | null
  remaining_amount: string | null
  selectable: boolean
  reason: string | null
  recommended: boolean
  recommendation_reason: string | null

  match_basis?: { same_original_amount: boolean; merchant: 'exact' | 'similar' | 'none'; reasons: string[] }
  original_currency_source?: null | { kind: 'transaction' | 'supplemental'; provider: string; provider_name?: string;
    evidence_id: string | null; detail: string }
}

export interface RefundCandidatesResp {
  month: string
  entry_id: string
  refund: { amount: string; currency: string; date: string; account: string; account_cn: string;
    original_amount: string | null; original_currency: string | null }
  candidates: RefundOriginalCandidate[]
  detail: string | null
}

export interface PrepaidTerms {
  expense_account: string
  start_month: string
  months: number
}

export interface ManualPrepaidTerms extends PrepaidTerms {
  base_amount?: string
}

export interface PrepaidPreview {
  cost: string
  currency: string
  start_month: string
  end_month: string
  first_amount: string
  last_amount: string
  estimated?: boolean
}

export interface Decision {
  account?: string

  transfer_account?: string
  durable?: boolean | null
  durable_name?: string

  durable_life_months?: number | null
  durable_residual_rate?: number | null
  durable_method?: string | null
  add_rule?: string[]
  confirmed?: boolean | null
  note?: string
  repayment?: RepaymentDecision | null
  external_purpose?: ExternalPurposeDecision | null
  refund?: { account: string; note: string; original?: never }
    | { original: RefundOriginalRef; note: string; account?: string } | null
  borrowing?: { liability_account: string; note: string } | null
  prepaid?: PrepaidTerms | null
}

export interface TransactionDisplayFields {
  voucher_ref?: import('./contracts/voucherReference').VoucherRef | null

  source_account_id?: string | null
  display_title?: string
  suggested_keywords?: string[]
}

interface CashComponent {
  currency: string

  amount: number

  fee: number | null
  purchase: number | null
}

export interface TransactionMoneyFields {
  cash_components?: CashComponent[]
  merchant_money?: { amount: number; currency: string } | null

  is_noncash?: boolean
  asset_changes?: { account: string; account_cn: string; currency: string; amount: string; direction: 'in' | 'out' }[]
  daily_effect?: { income: number; expense: number; included: boolean }
}

export interface ApprovedPurpose {
  kind: 'advance_cny' | 'repayment_cny' | 'counterparty_native'
  label: string
  account: string
  account_cn: string
  currency: string

  amount: string
  recognition_month: string
  recognition_rate: string | null
  source_valid: boolean
  read_only_reason: string
}

export interface QueueRow extends TransactionDisplayFields, TransactionMoneyFields {
  bank_narration?: string
  row_key: string
  payee: string
  narration: string
  amount: string
  account: string
  account_cn: string
  counter_account: string
  counter_cn: string
  display_narration: string
  counterparty: Counterparty
  description_evidence: DescriptionEvidence
}

export type DurablePreviewDecision = Pick<Decision,
  'durable_life_months' | 'durable_residual_rate' | 'durable_method'>

type AcquisitionRateBasis = 'source' | 'month_end' | 'transaction_date' | 'estimate'

interface DurablePreview {
  cost: number
  ccy: string

  monthly: number
  life_months: number
  residual_rate: number
  residual: number
  dep_total: number
  method: string
  first_period: string
  last_period: string
  last_amount: number
  original_amount?: string
  original_ccy?: string
  fx_rate?: string
  fx_date?: string
  fx_basis?: AcquisitionRateBasis
  fx_components?: {
    currency: string; amount: string; rate: string; cost: string; fx_date: string; fx_basis: AcquisitionRateBasis
  }[]
  estimated?: boolean
}

export interface DurableDraftPreview extends DurablePreview {
  first_amount: number
  period_count: number
  period_amounts_vary: boolean
  periods: { period: number; date: string; amount: number }[]
}

export interface QueueGroup {
  source_classified?: boolean
  classified_projection?: boolean
  decision_account_kind?: 'counter'
  decision_account_cn?: string
  approved_purpose?: ApprovedPurpose
  historical_decision?: Decision
  decision_warnings?: { code: string; detail: string }[]
  identity_recheck?: (WorkflowReviewTarget & { code: string }) | null
  saved_original?: { original: RefundOriginalRef; summary: RefundOriginalCandidate | null;
    valid: boolean; issue: { code: string; detail: string } | null } | null
  id: string
  reason: Reason
  date: string
  decision: Decision
  rule_classification: RuleClassification | null
  covered_by: { group_id: string; round: 'transfer' | 'n26_bridge_receipt'; sources: string[] } | null
  transfer_bridge?: { account_id: string; other_entry_id: string }
  actions: QueueActions
  decision_kind: DecisionKind
  decision_label: string | null
  decision_issue: DecisionIssue | null
  legacy_liability_transfer: boolean
  transfer_evidence: TransferEvidence
  resolved: boolean
  pending_valuation?: boolean
  rows: QueueRow[]

  duplicate_count: number
  durable_preview: DurablePreview | null
  prepaid_preview?: PrepaidPreview | null
  durable_defaults?: Pick<DurablePreview, 'method' | 'life_months' | 'residual_rate'> | null
  default_durable_name: string | null

  merge: { sources: string[]; round: MergeRound } | null

  transfer_account_cn: string | null

  enrich: { from: EnrichFrom; ref: string } | null

  reconfirm: Reconfirm | null
}

export type ReconcileReason = 'removed' | 'replaced' | 'changed'

export type ReconcilePrev =
  | { category_cn: string }
  | { transfer_account_cn: string }
  | null

export interface ReconcileInvalid {

  id: string

  kind: 'decision' | 'override'
  reason: ReconcileReason

  source: string | null
  prev: ReconcilePrev

  successor: string | null
}

export interface ReconcileView {

  prior_queue: boolean
  summary: ReconcileSummary

  by_reason: { removed: number; replaced: number; changed: number }

  invalidated: ReconcileInvalid[]
}

interface Reconfirm {
  from_id: string
  reason: ReconcileReason
  prev: ReconcilePrev
}

type EnrichFrom = 'wechathk_shot'

export type MergeRound = 'serial' | 'transfer' | 'n26_bridge_receipt'

interface TransferAccount {
  account: string
  name: string
  cn_l1: string
  root: string
  currencies: string[]
}

interface BalanceVerification {
  status: 'missing' | 'interim_unconfirmed' | 'needs_confirmation' | 'period_end_confirmed'
  as_of: string | null
  confirmed_on: string | null
  basis: 'user_confirmation' | 'legacy_formal' | null
  reason: string | null
}
interface BalanceRow {
  account: string
  cn: string
  multi: boolean
  value: string | string[]
  verification: BalanceVerification

  measurement: 'snapshot' | 'plain'
}

interface StatementBinding {
  account_id: string
  account: string
  start_month: string
}

export interface CommunityStatementBinding extends StatementBinding {
  currency?: string
  can_edit: boolean
  revision: string
  format_id: string
  mapping_revision: number
}

export interface N26StatementBinding extends StatementBinding {
  iban_tail: string | null
  iban_confirmed: boolean
}

export interface N26StatementReview extends N26StatementSummary {
  account_id: string
  account: string
  iban_digest: string
  iban_confirmed: boolean
  bank_opening: string | null
  book_opening: string | null
  opening_difference: string | null
  bank_closing: string | null
  book_closing: string | null
  closing_difference: string | null
  matched_count: number
  movements_agree: boolean
  statement_revision?: string
  saved_links?: {
    bank_row_id: string
    previous_peer: string
    date: string | null
    amount: string
    payee: string | null
  }[]
  conflicts?: {
    bank_row_id: string
    explicit_required?: boolean
    selected_voucher_ref?: import('./contracts/voucherReference').VoucherRef | null
    date: string
    amount: string
    payee: string
    candidates: {
      date: string
      counterpart_account: string
      voucher_ref: import('./contracts/voucherReference').VoucherRef
    }[]
  }[]
  matches: {
    date: string
    amount: string
    payee: string
    counterpart_account: string
    voucher_ref: import('./contracts/voucherReference').VoucherRef
  }[]
}

export interface QueueDoc {
  balances?: { n26_statement?: N26StatementReview | null }
  correction_notices?: import('./contracts/correctionNotice').CorrectionNotice[]
  payment_reconciliation?: PaymentReconciliation | null
  month: string
  exists: boolean

  rev: string
  source: string
  counts: {
    items: number; groups: number; unresolved: number
    pending_balances: number; pending_valuation?: number; by_reason: Partial<Record<Reason, number>>
  }
  groups: QueueGroup[]
  manual_rows: BalanceRow[]

  auto_rows: { account: string; cn: string; values: string[]
               measurement: 'snapshot' | 'plain' }[]

  overrides_pending: { count: number; latest_decided_on: string | null }

  transfer_accounts: TransferAccount[]

  reconcile: ReconcileView | null

  alipayhk_reconcile?: AlipayHKReconcileReport | null
}

export interface BalanceWriteResult {
  rev: string
  pending_balances: string[]
  counts?: { pending_balances: number }
  balance_view?: {
    month: string; base_rev: string; rev: string
    rows: Pick<BalanceRow, 'account' | 'value' | 'verification'>[]
  }
}

export interface QueuePatched {
  rev: string
  queue_view?: 'classified' | 'review'
  queue?: QueueDoc
  rule_effects?: RuleEffect[]

  resolved: Record<string, boolean>

  cleared: string[]

  needs_reapply: boolean

  counts: Pick<QueueDoc['counts'], 'unresolved' | 'pending_balances' | 'pending_valuation'>
}

interface AccountRow {
  account: string
  cn_l1: string
  cn_l2: string
  side: 'exp' | 'inc'
}

export interface AccountGroup {
  cn_l1: string
  side: 'exp' | 'inc'
  rows: AccountRow[]
}

export interface Vocab {
  exp: string[]
  inc: string[]
}

export type AccountCreationSide = 'exp' | 'inc' | 'counter'

export type CreateAccountInput = (
  | { side: 'counter'; intent?: 'create_distinct' }
  | { side: 'exp' | 'inc'; cn_l1: string }
) & {

  name: string

  note?: string
}

export interface AccountCreated {
  counter_label?: string

  account: string
  cn_l1: string
  cn_l2: string
  side: AccountCreationSide
  mode: 'written' | 'existing' | 'snippet'

  created: boolean

  snippet?: string
  reason?: string
}

export interface AccountBadRequest {
  error: string
  detail: string
  field?: string
  vocab?: Vocab
}

export interface RulePreview {
  total: number
  taken_by_higher: number
  taken_by_same_earlier: number

  effective: number
  duplicate_rule: boolean
  disabled_duplicate?: boolean
  future_duplicate?: string
  conflicting_account?: string
  pending_duplicate?: boolean
  samples: {
    id: string; date: string; payee: string; narration: string
    display_narration: string
    amount: string | null
    currency: string | null
    direction: QueueDirection
    account: string | null
    account_cn: string | null
    target_account: string | null
    target_cn: string | null
    status: 'would_change' | 'protected_decision' | 'blocked_higher' | 'blocked_earlier'
      | 'invalid_direction' | 'unsupported_source' | 'unchanged'
    would_change: boolean
    current_account: string | null
    current_cn: string
    blocked_by: { account: string; account_cn: string; priority: number; keyword: string } | null
  }[]
}

interface BookBalance {
  book: Record<string, number>

  dropped_ccys: string[]

  manual_outside_block: boolean
}
export type BookBalances = Record<string, BookBalance>

export interface UploadOriginal {
  name: string
  size: number
  mtime: number

  version: string
}

export interface UnknownFile extends UploadOriginal {
  statement_error?: boolean
  owner: string | null
  reason: string
}

export interface UploadResult extends UploadOriginal {
  account_id?: string
  statement_summary?: StatementSummary
  channel: string
  replaced: boolean

  seq?: number

  unchanged?: boolean

  duplicate_of?: string
}

export type IdentifyReasonCode =
  | 'ok' | 'pdf_locked' | 'xlsx_unparseable' | 'unsupported'
  | 'period_mismatch' | 'parse_failed' | 'ocr_unavailable'

export type IdentifyAction = 'update_password' | 'reupload' | 'update_app'

interface IdentifyReason {
  code: IdentifyReasonCode

  detail: string
  action: IdentifyAction | null

  channel?: string

  log?: string
}

interface IdentifyWindow {
  kept_txns: number
  other_month_txns: number
  other_month_by_month: Record<string, number>
  other_month_records: number
}

type AlipayHKReconcileStatus =
  | 'matched' | 'amount_conflict' | 'refund_pending' | 'wallet_unmatched'
  | 'bank_unmatched' | 'ambiguous' | 'merchant_conflict'

interface AlipayHKSourceFact {

  account_cn?: string | null
  date: string

  amount: string
  currency: string
  merchant: string
  source: { file: string; line: number }
}

interface AlipayHKReconcileItem {

  account_id?: string | null
  account_name?: string | null
  status: AlipayHKReconcileStatus
  wallet?: AlipayHKSourceFact
  bank?: AlipayHKSourceFact

  needs_confirmation: boolean
}

interface AlipayHKReconcileReport {
  version: number
  month: string | null
  mode: 'za_bank_cash' | 'wallet_bank_cash'
  blocking: boolean
  code: 'ok' | 'target_month_required' | 'bank_source_missing'
    | 'history_unreadable' | 'reconcile_failed'
  notice: string
  counts: Partial<Record<AlipayHKReconcileStatus, number>>
  items: AlipayHKReconcileItem[]

  dependencies: Record<string, string>
}

export interface IdentifyFile extends UploadOriginal {

  recognized: boolean

  importer: string | null
  reason: IdentifyReason

  window: IdentifyWindow | null

  notice: string | null

  role: ChannelRole

  enrich: { items: number; partial: number; unreadable: number } | null

  alipayhk_reconcile?: {
    blocking: boolean
    code: string
    counts: Partial<Record<AlipayHKReconcileStatus, number>>
    notice: string
  } | null
}

interface ScreenshotEnrichSummary {

  files: number

  status: 'ok' | 'ocr_unavailable'

  detail?: string

  items: number

  in_month: number

  other_month: number

  partial: number

  unreadable: number

  matched: number

  unmatched: number

  ambiguous: number

  rows_total: number

  rows_unmatched: number
}

interface WechatBillEnrichSummary {
  matched: number
  unmatched: number
  ambiguous: number
  unmatched_wallet: number
  ambiguous_wallet: number
  bank_rows: number
  wallet_rows: number
  wallet_rows_received: number
  other_month_wallet: number
  unscoped_wallet: number
  target_month_unresolved: boolean
}

export type EnrichSummary = ScreenshotEnrichSummary | WechatBillEnrichSummary

export interface IdentifyResult {
  payment_reconciliation?: PaymentReconciliation | null
  month: string

  ran: boolean

  files: IdentifyFile[]
  blocking: boolean

  exit_code?: number

  unrecognized?: string[]

  stderr_tail?: string

  detail?: string

  enrich?: Record<string, EnrichSummary> | null

  alipayhk_reconcile?: AlipayHKReconcileReport | null
}

interface PaymentIssue {

  account_id?: string | null
  account_name?: string | null
  source: string
  status: 'unmatched' | 'ambiguous' | 'amount_conflict' | 'missing_evidence' | 'parse_failed'
  detail: string
  group_id?: string | null
  date?: string | null
  account?: string | null
  amount?: string | null
  currency?: string | null
  code?: string
  evidence?: {
    bank?: PaymentSourceFact | null
    wallet?: PaymentSourceFact | null
    candidates?: { side: 'bank' | 'wallet'; fact: PaymentSourceFact; differences: string[]; choice?: string | null }[]
  }
  coverage?: { from: string; to: string; file: string }[]
  required_evidence?: string[]
  counts?: { bank_candidates?: number; wallet_candidates?: number; unmatched_wallet?: number; ambiguous_wallet?: number; history_errors?: number }
}
export interface PaymentSourceFact {
  account_cn?: string | null
  date: string | null
  amount: string | null
  currency: string | null
  merchant: string | null
  time?: string | null
  source: EvidenceSource | null
  narration?: string
  account?: string | null
}
export interface PaymentReconciliation {
  status: 'not_run' | 'ok' | 'attention' | 'blocked'
  blocking: boolean
  detail: string | null
  counts: { issues: number; groups?: number }
  actions: ('upload' | 'extract' | 'inspect_evidence')[]
  issues: PaymentIssue[]
  groups?: PaymentEvidenceGroup[]
}

interface TrendGeom {
  w: number; h: number; poly: string; area: string
  dots: { x: number; y: number; label: string; val: string }[]
}

interface SankeyNode {
  x: number; y: number; h: number; ly: number
  label: string; v: string; color: string
}

interface SankeyGeom {
  w: number; h: number; bar: number
  flows: { path: string; color: string }[]
  left: SankeyNode[]
  right: SankeyNode[]
  hub: { x: number; y: number; h: number; label: string; v: string }
}

interface ExpoGeom {
  w: number; h: number; zero_x: number
  rows: {
    label: string; x: number; y: number; w: number; h: number
    color: string; vx: number; val: string; fill: string

    anchor: 'start' | 'middle' | 'end'
  }[]
}

interface Pool {
  name: string
  v: number
  share: number | null
  color: string

  pnl: number | null
}

interface Pulse {
  net: number; fv: number; fx: number
  income: number; expense: number

  saving: number | null
  daily: number; debt: number; check: number

  surplus: number

  remeasure: number

  bars: { fv: number; fx: number; remeasure: number }
}

interface Holding {
  name: string; src: string; qty: string
  account_id?: string
  mkt: number

  pnl: number | null

  ret: number | null
  share: number
  measured: 'cost' | 'fair'
}

interface SnapHolding {
  name: string; ccy: string; mkt: number; share: number; recon: string
}

export interface Holdings {
  total: number; pnl: number
  market: Holding[]
  snapshot: SnapHolding[]

  dust_n: number; dust_v: number

  cost_measured_n: number
}

export interface FeedRow extends TransactionDisplayFields, TransactionMoneyFields {
  approved_purpose?: ApprovedPurpose

  note?: string
  bank_narration?: string
  date: string; ym: string
  who: string; sub: string

  payee: string
  narration: string

  transaction_kind: string
  allowed_actions: string[]
  confirmation_target: { month: string; group_id: string } | null
  repayment_breakdown: RepaymentBreakdown | null
  kind: 'exp' | 'inc' | 'mut' | 'fin'
  chip: string; account: string
  account_ids?: string[]

  channel: string

  channel_id: string | null
  tags: string
  amt: number; ccy: string

  amt_cny: number | null

  period_amt_cny?: number | null
  cash_movements?: { account: string; account_cn?: string; currency: string; amount: string; amount_cny: number; category: string; counterparty_name?: string; counterparty_account?: string }[]
  cash_unresolved?: boolean

  id: string | null
  display_narration: string
  counterparty: Counterparty
  description_evidence: DescriptionEvidence

  source: 'manual' | 'bill' | 'other'

  editable: boolean

  editable_fields: string[]

  version: string

  closed_month: boolean

  category: string | null

  category_cn: string | null

  category_ambiguous: boolean

  is_transfer: boolean
}

export interface Transactions {
  date_range?: { from: string | null; to: string | null }
  total: number; page: number; size: number; pages: number
  rows: FeedRow[]
  facets: { months: string[]; accounts: string[]; account_options?: { value: string; label: string }[] }
}

export type EntryKind = 'expense' | 'income' | 'transfer'

export interface CreateEntryInput {
  kind: EntryKind

  date: string

  account_id: string

  sub_account?: string

  amount: string

  currency?: string

  category?: string
  prepaid?: ManualPrepaidTerms | null

  to_account_id?: string
  to_sub_account?: string

  note?: string

  payee?: string
}

export interface UpdateEntryInput {

  version: string
  kind?: EntryKind
  account_id?: string
  sub_account?: string
  date?: string
  amount?: string
  currency?: string
  category?: string
  prepaid?: ManualPrepaidTerms | null
  to_account_id?: string
  to_sub_account?: string
  note?: string
  payee?: string

  add_rule?: string[]

  transfer_account_id?: string

  transfer_sub_account?: string
}

export interface UndoEntryInput {

  version: string
  undo: true
}

export interface EntryOption {
  account: string
  name: string
}

export interface EntryBadRequest {
  error: string
  detail: string

  field?: string
  options?: EntryOption[]
}

export interface EntryConflict {
  error: string
  reason?: 'closed_month' | 'conflict'
  detail?: string

  month?: string
  next_action?: NextAction

  version?: string
  entry?: unknown
}

export interface EntryWriteResult extends TransactionDisplayFields, TransactionMoneyFields {
  double_entry?: import('./doubleEntry').DoubleEntryInput
  approved_purpose?: ApprovedPurpose
  id?: string

  month?: string
  source?: 'manual' | 'bill'
  date?: string
  payee?: string

  note?: string
  postings?: { account: string; account_cn: string; amount: string; currency: string }[]

  category?: string | null

  category_cn?: string | null

  category_ambiguous?: boolean

  is_transfer?: boolean

  version?: string
  editable?: boolean
  editable_fields?: string[]

  deleted?: boolean

  needs_reapply?: boolean

  prev_account?: string | null

  pending?: {
    account?: string; transfer_account?: string
    note?: string; add_rule?: string[]
  }

  cleared?: boolean

  closed_month?: boolean

  closed_months?: string[]

  needs_reclose?: boolean

  next_action?: NextAction
}

type CcyDict = Record<string, number>

interface StmtRow { label: string; ccy: CcyDict; cny: number }
interface StmtGroup {
  group: string; rows: StmtRow[]; sub_ccy: CcyDict; sub_cny: number
}
interface IsGroup {
  group: string; ccy: CcyDict; cny: number
  detail: { label: string; ccy: CcyDict; cny: number }[]
}

export interface NoteDecisionItem {
  key: string; before: unknown; after: unknown; tier: string; standard: string
}

export interface NoteItem {
  id?: string
  kind?: string
  section?: string
  heading: string
  paragraphs: string[]
  fields?: Record<string, unknown> & {
    decision_items?: NoteDecisionItem[]
    effect_scope?: 'decision'
    effect_lines?: string[]
  }
}

export interface NoteSection {
  key: string; no: string; title: string; standard: string
  empty: boolean; note: string | null; items: NoteItem[]
}

export interface ReportNotes {
  version: number
  month: string
  sections: NoteSection[]
  formats?: Record<string, { key: string; label: string; type: string }[]>
  summary: {
    events: number
    kinds: Record<string, number>

    kind_sections?: Record<string, string>
  }
}

export interface Statements {
  month: string
  cutoff: string
  closed: boolean
  months: { m: string; closed: boolean }[]
  bs: {
    assets: StmtGroup[]; a_ccy: CcyDict; a_cny: number
    liabs: StmtGroup[]; l_ccy: CcyDict; l_cny: number
    eq_ccy: CcyDict; fixed: number
    pnl_ccy: CcyDict; pnl_cny: number
    eq_total: number

    check: number
  }
  is: {
    inc: IsGroup[]; inc_total: number
    exp: IsGroup[]; exp_total: number
    net: number
  }
  cf: StmtRow[]
  journal: unknown[]
  rates: CcyDict
  rates_open: CcyDict
  hist: { month: string; rates: CcyDict }

  as_issued?: boolean

  archive?: string

  created_at?: string

  notes?: ReportNotes
}

export interface CloseArchive {
  month: string

  archive: string
  created_at: string | null
  watermark: unknown
}

export interface Recon {
  checked_through?: string
  scope?: 'through'
  neg_blocking?: number
  neg_derived?: number
  neg_details?: { account: string; label: string; currency: string; first_date: string; min_date: string; min_balance: number; severity?: 'error' | 'warning'; basis_kind: 'observed_or_booked' | 'derived_clearing' | 'opening_reconstruction'; effective_from: string | null; evidence: string[]; min_balance_raw: string }[]
  explained_opening?: { account: string; label: string; currency: string; first_date: string; min_date: string; min_balance_raw: string; effective_from: string; evidence: string[]; basis_kind: 'opening_reconstruction' }[]
  neg: number
  month_over: boolean
  gaps: string[]
}

export interface Summary {
  as_of: string
  month: string
  bal_errs: number

  flow_month: string
  flow_live: boolean

  requested_month?: string
  closed?: boolean
  hero: { net: number; delta: number; trend: TrendGeom | null }
  pools: Pool[]
  pulse: Pulse
  recon: Recon
  sankey: SankeyGeom | null
  expo: ExpoGeom | null
  spend_cats: { name: string; v: number; children?: { name: string; v: number; account?: string }[] }[]
  income_cats: Summary['spend_cats']
  holdings: Holdings
  registers: {
    unit: UnitReg[]
    snap: SnapReg[]
    fixed: FixedReg[]
    shared_adjustments?: { account: string; label: string; currency: string; amount: number }[]
  }
}

interface UnitReg {
  src: string; cmdty: string; qty: string
  cost: number; cost_ccy: string

  px: number | null; mkt: number | null; mkt_ccy: string | null; mkt_cny: number

  adj: number | null
  measured: 'cost' | 'fair'

  cost_method: 'weighted_average' | 'fifo'
  lot_cost: number | null
  lot_diff: number | null
}
interface SnapReg { name: string; ccy: string; mkt_cny: number }
interface FixedReg {
  name: string; cost: number; ccy: string
  monthly: number; k: number; accum: number; net: number
}

export interface InvestRealizedIssue {
  ref: string
  reason: string

  transaction_cash: [account: string, currency: string, amount: string][]
}

interface InvestRealized {

  realized_cumulative: number | null
  known_realized_cumulative?: number
  realized_issues?: InvestRealizedIssue[]
}

export interface InvestHoldingRow extends InvestRealized {
  account_id?: string
  kind: 'lots' | 'balance'
  symbol: string

  account: string

  qty: string | null
  cost: number
  cost_ccy: string

  market_value: number | null
  unrealized: number | null

  method: string | null

  price_asof?: string
}

interface InvestHoldings {
  rows: InvestHoldingRow[]
  total_market_value: number
  total_unrealized: number

  total_realized: number | null
  known_realized?: number | null
}

export interface InvestAllocationRow {
  group: string
  cny: number

  share: number
}

export interface InvestReturnRow {
  month: string

  r: number | null
  note: string | null
}

interface InvestBenchmarkRow { month: string; r: number | null }

interface InvestBenchmark {
  symbol: string
  months: InvestBenchmarkRow[]
  twr: number | null
}

interface InvestLineSeries {
  poly: string
  dots: { x: number; y: number; label: string; val: string }[]
}

interface InvestReturnsChart {
  w: number; h: number

  zero_y: number
  labels: string[]
  port: InvestLineSeries | null

  bench: InvestLineSeries | null
}

export interface InvestReturnExclusion {
  currency?: string | null
  account_id: string; account: string; symbol: string
  valuation_issue: InvestValuationIssue; as_of: string
}

export interface ComparableInvestReturns {
  months: InvestReturnRow[]
  twr: number | null
  chart: InvestReturnsChart | null
  excluded: InvestReturnExclusion[]
}

export interface InvestReturns {
  months: InvestReturnRow[]

  twr: number | null
  chart: InvestReturnsChart | null
  comparable?: ComparableInvestReturns
}

export interface InvestSummary {
  requested_month?: string
  closed?: boolean
  as_of: string

  prices_as_of: string | null
  holdings: InvestHoldings
  period_totals?: InvestRangeTotals
  valuation_gaps?: InvestValuationGap[]
  selected_return?: InvestReturnRow
  allocation: InvestAllocationRow[]
  returns: InvestReturns

  benchmark: InvestBenchmark | null
}

export interface CredField {
  key: string
  label: string
  placeholder?: string
  secret?: boolean
  hint?: string

  optional?: boolean
}

interface Howto {
  url: string
  steps: string[]
  warn?: string
}

export interface CatalogChannel {
  group?: string
  group_en?: string
  name_en?: string
  source_en?: string
  id: string
  instance_mode: 'singleton' | 'fixed_slots' | 'tail' | 'multiple'
  name: string
  region: string
  kind: 'file' | 'api'

  source: string
  ext?: string[]

  needs?: CredField[]

  slots?: { key: string; name: string }[]
  creds?: CredField[]
  howto?: Howto

  role: ChannelRole

  enriches: string[] | null

  multi: boolean
}

type ChannelRole = 'source' | 'enrichment'

export interface SelectedAsset {
  channel: string
  slot?: string
  label: string
  tail?: string
  transfer_tail?: string | null

  account_id?: string | null
  funding_account_id?: string | null
  funding_sub_account?: string | null

  display_name?: string

  secrets?: Record<string, boolean>
  [k: string]: unknown
}

export type AccountType = 'cash' | 'bank' | 'broker' | 'crypto' | 'credit' | 'other'

export type AccountDirectoryGroup = string
export interface AccountGroupDisplay { id: AccountDirectoryGroup; name: string; name_en?: string }

export type AccountDirectory =
  | { kind: 'product'; group: AccountDirectoryGroup; currency?: string; currencies?: string[]
      source_methods: { kind: 'local_statement' | 'online_connection' | 'manual'; label: string; channel?: string }[] }
  | { kind: 'member'; owner_id: string; role: 'investment' | 'receivable' | 'technical' | 'ledger' | 'balance' }
  | { kind: 'counterparty' | 'category' | 'ledger' }

export interface StatementSourceProvider {
  institution?: {name:string;name_en:string;export_name:string;export_name_en:string;region?:string;aliases?:string[]}
  available?: boolean
  local_mapping?: boolean
  community_csv?: boolean
  product?: StatementProduct
  currencies?: string[]
  identity_required?: boolean
  currency_required?: boolean
  id: string; name: string; name_en?: string | null; source?: string | null; ext?: string[] | null;
  needs: { key: string; name: string; name_en?: string | null; type: string; optional?: boolean }[];
  binding: N26StatementBinding | CommunityStatementBinding | null; upload_href: string | null
}

export interface BankIdentity {
  name: string
  name_en?: string | null
  tail: string
}

export interface RegistryAccount {
  bank?: BankIdentity
  registration_channel?: string
  account_product?: 'credit_card'
  id: string
  name: string
  type: AccountType

  directory?: AccountDirectory
  statement_sources?: StatementSourceProvider[]

  measurement?: 'snapshot'
  currency: string

  status: 'active' | 'closed' | 'deleted'

  beancount_accounts: string[]

  source: {
    kind: 'channel' | 'manual'
    channel?: string | null
    slot?: string | null
    tail?: string | null
  }

  renamed: boolean

  capabilities: AccountCapabilities

  capability_reasons: Partial<Record<keyof AccountCapabilities, string>>

  deleting?: boolean
}

interface AccountCapabilities {
  can_bind_n26_statement?: boolean

  can_close: boolean

  can_reopen: boolean

  can_rename: boolean

  can_delete: boolean

  can_book: boolean
}

export type AccountActionCap = 'can_rename' | 'can_close' | 'can_reopen' | 'can_delete'

export interface CredentialVerification {
  state: 'unverified' | 'verified' | 'limited' | 'failed'
  checked_at: string | null
  code: string | null
  message: string | null
}
export interface CredStatus {
  limited_hint?: string
  limited_hint_en?: string
  channel: string
  name: string
  configured: boolean
  verification: CredentialVerification
  missing: string[]
  fields: CredField[]
  howto?: Howto
}

export interface SetupAccounts {

  mode: 'written' | 'snippet' | 'unchanged'

  count: number
  path: string

  created: string[]

  skipped: string[]

  snippet?: string
  reason?: string
}

export interface SetupSaved {
  assets: SelectedAsset[]
  accounts: SetupAccounts | null
}

export interface CreateSetupAssetInput {
  channel: string
  label?: string
  opened_on?: string
  revision: string
  idempotency_key: string
  funding_account_id?: string | null
  funding_sub_account?: string | null
}
export interface SetupAssetCreated {
  asset: SelectedAsset
  accounts: SetupAccounts
  revision: string
  created: true
}

export type SetupSaveMode =
  | { createAccounts: false }
  | { createAccounts: true; openedOn: string }

export type FundingTarget = { account_id: string; account: string }
export type WalletFunding = {
  id: string
  name: string
  name_en?: string | null
  mode: 'card' | 'settlement' | 'screenshot' | 'topup'
  selected: FundingTarget[]
  options: (FundingTarget & { name: string; bank?: BankIdentity })[]
  automatic: boolean
  can_auto?: boolean
}

export interface FundingAccount {
  bank?: BankIdentity
  account_id: string
  name: string
  channel: string
  sub_accounts: { account: string; name: string; currencies: string[] }[]
}

export interface SetupState {
  functional_currency?: string
  managed_accounts?: import('./accountRegistration').ManagedAccountOptions
  account_groups?: AccountGroupDisplay[]
  n26_binding?: N26StatementBinding | null
  initialization: import('./initializationTypes').Initialization
  revision: string
  assets: SelectedAsset[]
  configured: boolean
  credentials: CredStatus[]
  genesis: GenesisState

  accounts: RegistryAccount[]

  funding_accounts?: FundingAccount[]
  wallet_funding?: WalletFunding[]
}

export interface BookAccount {
  account: string
  root: string
  currencies: string[]
  cn_l1: string
  cn_l2: string
  date: string | null

  technical_open?: boolean
  closed: boolean
  closed_date: string | null

  status: 'active' | 'closed'

  deleted: boolean

  account_id: string | null

  display_name: string

  cn_l3: string | null

  cn_l4: string | null

  structural: boolean

  l3_source?: string
}

type TreeKind = 'l1' | 'l2' | 'l3' | 'attr'

export interface TreeNode {

  kind: TreeKind

  label: string
  root: string
  root_cn: string

  side?: 'exp' | 'inc'

  children: TreeNode[]

  account?: string

  account_id?: string

  display_name?: string

  structural?: true

  closed?: true

  item_id?: string

  source?: string
}

export interface AccountLevel {
  cn_l3: string | null
  cn_l4: string | null
  structural: boolean
  l3_source?: string
}

export interface AccountsTree {
  tree: TreeNode[]
  levels: Record<string, AccountLevel>
}

export interface AccountBalance {

  ccy: Record<string, number>

  cny_by_ccy: Record<string, number | null>

  cny: number

  cny_missing?: string[]
}

export interface BalancesResp {

  month: string

  requested_month: string | null

  closed: boolean

  issued_archive?: string | null

  basis: 'closed' | 'live'

  as_of: string

  cutoff: string

  currencies: string[]

  rates: Record<string, number>

  unconvertible: string[]

  accounts: Record<string, AccountBalance>
}

interface DeletedAccount {
  account: string

  date: string

  deleted_at: string

  entries: number
  months: string[]
  account_id: string | null
  display_name: string
}

export interface GenesisState {
  frozen: boolean
  policy_missing?: boolean
  month: string | null
  sha256: string | null
  current_sha256: string | null

  drifted: boolean | null
  locked: string[]

  drift_locked: { key: string; baseline: unknown; current: unknown }[]
}

export interface OpeningBalanceRow {
  account: string
  pad_date: string
  balance_date: string
  amount: string
  currency: string
  note: string
}

export interface BookingState {
  opening_revision: string
  opening_rows: OpeningBalanceRow[] | null
  opening_blocked?: boolean
  account_products?: { id: 'credit_card'; root: string; cn_l1: string; currencies: string[] }[]
  functional_currency?: string
  accounts: BookAccount[]

  deleted: DeletedAccount[]

  registry: RegistryAccount[]
  genesis: GenesisState

  writable: { accounts: boolean; opening: boolean }
  equity_account: string
}

export interface SaveResult {
  mode: 'written' | 'snippet'
  count: number
  path: string
  status?: string
  snippet?: string
  reason?: string
}

type PolicyTier = 'immutable' | 'policy' | 'estimate' | 'technical'

export interface PolicyKey {
  key: string
  value: unknown
  tier: PolicyTier
  tier_cn: string

  basis: string
  editable: boolean

  implemented: string[] | null

  user_facing: boolean
}

interface DurableEstimate {
  from: string
  life_months?: number | null
  residual_rate?: number | null
  method?: string | null
  reason: string
  decided_on?: string

  effect?: {
    monthly_before: number; monthly_after: number
    last_period_before: string | null; last_period_after: string | null
  }
}

export interface DurableEstimateInput {
  from: string
  life_months?: number
  residual_rate?: number
  method?: string
  reason: string
  decided_on?: string
}

interface DurableSegment {
  from_month: string
  life_months: number
  residual_rate: number
  method: string

  monthly: number
}

export interface DurableItem {
  id: string
  name: string
  date: string
  cost: number
  ccy: string

  life_months: number
  residual_rate: number
  method: string
  monthly: number
  k: number
  accum: number
  net: number
  dep_end: string | null
  segments: DurableSegment[]
  estimates: DurableEstimate[]
  schedule: { month: string; amount: number }[]
}

export interface DurablesSnapshot {
  rev: string
  last_closed_month: string | null
  last_issued_month: string | null
  earliest_effective: string
  policy: {
    treatment: string; method: string
    life_months: number; residual_rate: number
    capitalize_min: Record<string, number>
  }
  items: DurableItem[]
}

export interface DurablePreviewOut {
  id: string
  effective_from: string
  monthly_before: number
  monthly_after: number
  last_period_before: string | null
  last_period_after: string | null
  months_changed: number
  samples: { month: string; before: number; after: number }[]
  restated_closed: number
  can_save: boolean
  save_blocker: { field: string; detail: string } | null
}

interface PolicyChangeRow {
  key: string

  from: unknown
  to: unknown

  affected_accounts?: string[]
}

export interface Amendment {
  id: string
  effective_from: string
  basis: string
  apply: string
  reason: string
  set: Record<string, unknown>

  summary: string

  changes: PolicyChangeRow[]
}

export interface PolicySaved {
  rev: string
  id: string
  amendment: Amendment
  affected_months: string[]
  restated: boolean
}

export interface PolicyRecovery {
  token: string
  id: string
  effective_from: string
  summary: string
  affected_months: string[]
  restated: boolean
}

export interface PolicySnapshot {
  rev: string
  profile: string
  locked: string[]
  last_closed_month: string | null

  earliest_effective: string | null
  keys: PolicyKey[]

  genesis: { month: string | null; summary: string } | null
  amendments: Amendment[]
}

interface RestateMonth {
  month: string

  closed: boolean

  available: boolean
  changed: boolean
  net_before: number | null
  net_after: number | null
  net_delta: number
  assets_delta: number
  liabs_delta: number
  equity_delta: number
}

export interface RestateReport {
  ok: boolean
  error: string | null
  effective_from: string | null
  closed_through: string | null
  affected_months: string[]
  changed: boolean

  unavailable: string[]
  changes: {
    key: string; before: unknown; after: unknown
    tier: string; tier_cn: string; basis: string
  }[]
  months: RestateMonth[]

  cumulative: {
    net_delta: number; assets_delta: number
    liabs_delta: number; equity_delta: number
  }
  engines: { engine: string; code: number; tail: string }[]
}

export interface PolicyPreview {
  effective_from: string
  periods: { month: string; state: string; closed: boolean; effect: string }[]
  entries: {
    rewritten: number; unchanged: number
    restated_closed?: number
    samples: { month: string; name: string; before: number | null
               after: number | null; closed: boolean }[]
  }
  deltas: {
    monthly_before?: number | null; monthly_after?: number | null
    last_period_before?: string | null; last_period_after?: string | null
    total_changed?: boolean
  }
  blocking: { code: string; key?: string; month?: string; msg: string }[]

  restate: RestateReport | null

  notes: { key: string; text: string }[]
  digest: string
}

interface WorkspaceInfo {
  role: 'primary' | 'sample' | 'ledger'
  can_rename: boolean
  can_delete: boolean
  id: string
  name: string
  exists: boolean
}

export interface WorkspaceList {
  current: string
  workspaces: WorkspaceInfo[]

  public_demo: boolean
}

export interface DemoProvisionResult {
  workspace: string
  root: string
  month: string
  accounts: number
  transactions: number
  durables: number
}

export interface LedgerRow {
  id: string
  name: string
  root: string
  created: string
}

interface LedgerListRow extends LedgerRow {
  exists: boolean
}

export interface LedgerList {
  main: string | null
  current: string
  ledgers: LedgerListRow[]
}

export interface LedgerDeleted {
  id: string
  name: string
  root: string

  trashed: string | null
  deleted_dir: boolean
}

export interface CloseAccountResult {

  mode: 'written' | 'snippet' | 'unchanged'
  account: string
  closed_date: string | null
  count: number
  path: string
  status?: string
  snippet?: string
  reason?: string

  warnings: string[]
}

interface EraseChannel {
  channel: string
  slot: string | null
  name: string
  label: string
  kind: string | null

  shared_accounts: string[]
}

interface EraseFile {
  month: string
  name: string
  channel: string
  size: number
}

interface EraseMonth {
  month: string
  in_ledger: boolean
  has_files: boolean
}

interface EraseArchive {
  month: string
  archive: string
  created_at: string | null
  watermark: string | null
}

interface EraseManualEntry {
  file: string
  line: number
  text: string
  context: string
}

export interface ErasePlan {
  account: string
  cn_l1: string
  cn_l2: string
  opened: string
  closed: boolean
  closed_date: string | null
  channels: EraseChannel[]
  files: EraseFile[]
  months: EraseMonth[]
  archives: EraseArchive[]
  manual_entries: EraseManualEntry[]
  token: string
}

export interface EraseResult {
  account: string
  closed: CloseAccountResult
  files: {
    removed: { month: string; name: string }[]
    failed: { month: string; name: string; detail: string }[]
  }
  stale: { month: string; marked: string | null; files: number }[]
  archives: { month: string; archive: string; trashed: string }[]
  manual_entries: EraseManualEntry[]
}

export interface AccountRenameResult {
  id: string

  name: string

  renamed: boolean

  previous_name: string
}

export interface AccountCloseResult {
  account_id: string

  display: string

  mode: 'written' | 'snippet' | 'unchanged'

  count: number

  accounts: CloseAccountResult[]

  warnings: string[]
}

interface InstancePlanView {
  channel: string | null
  slot: string | null
  tail: string | null

  transfer_tail?: string | null

  label: string

  name: string
  kind: 'file' | 'api' | null

  accounts: string[]

  secrets: Record<string, boolean>
}

export interface AccountPlanRow {
  account: string
  cn_l1: string
  cn_l2: string

  opened: string
  closed: boolean
  closed_date: string | null

  mode: 'drop' | 'forward'
  drops_declaration: boolean
  keeps_history: boolean

  references: string[]
  months: string[]
  entries: number

  balance: Record<string, string>

  balance_gate: boolean
}

interface CredentialPlan {
  channel: string
  name: string

  file: string

  present: boolean
}

interface DeleteJournalView {

  account: string
  display: string
  scope: 'account' | 'manual'

  token: string

  date: string

  started_at: string

  done: string[]

  pending: string[]

  steps: {
    id: string
    what: string
    state: 'pending' | 'done' | 'failed'
    detail?: string
  }[]

  detail: string
}

export interface DeletePlan {

  account: string

  scope: 'account' | 'manual'

  instance: InstancePlanView | null

  display: string
  accounts: AccountPlanRow[]

  credentials: CredentialPlan | null

  unchecks_source: boolean

  cn_l1: string
  cn_l2: string
  opened: string
  closed: boolean
  closed_date: string | null
  mode: 'drop' | 'forward'
  drops_declaration: boolean
  keeps_history: boolean
  references: string[]
  months: string[]
  entries: number

  balance: Record<string, string>
  balance_gate: boolean

  blocked: string | null

  can_delete: boolean

  notes: string[]

  token: string

  journal: DeleteJournalView | null

  resumable: boolean
}

interface DropResult {

  mode: 'written' | 'absent' | 'manual'
  account: string
  count: number

  path: string

  status?: string

  reason?: string
}

interface AccountExecuteRow {
  account: string
  mode: 'drop' | 'forward'

  dropped: DropResult | null

  closed: CloseAccountResult | null
  kept_history: boolean

  entries?: number

  months?: string[]
}

interface CredentialResult {
  channel: string
  name: string
  file: string

  present: boolean

  deleted: boolean

  detail?: string
}

interface FailedStep {

  what: string

  account: string | null

  channel: string | null

  detail: string
}

interface DeleteGroupResult {
  account: string
  scope: 'account'
  instance: InstancePlanView
  display: string
  mode: 'drop' | 'forward'

  setup: { removed: boolean; remaining: number } | null

  credentials: CredentialResult | null

  accounts: AccountExecuteRow[]
  failed: FailedStep[]

  deleted_at: string
  kept_history: boolean

  entries: number
  months: string[]

  resumed: boolean

  incomplete: boolean

  notes: string[]
}

interface DeleteSingleResult {
  account: string
  scope: 'manual'
  mode: 'drop' | 'forward'

  dropped: DropResult | null

  closed: CloseAccountResult | null

  deleted_at: string | null
  kept_history: boolean
  entries?: number
  months?: string[]

  notes: string[]
  resumed: boolean

  incomplete: boolean
}

export type DeleteResult = DeleteGroupResult | DeleteSingleResult

interface UploadPresentation {
  strict_ext?: boolean
  placement?: 'statement' | 'support'
  icon?: string
  title?: string
  title_en?: string
  button?: string
  button_en?: string
  hint?: string
  hint_en?: string
  recovery_action?: string
}

export interface UploadChannelRow {
  bank?: BankIdentity
  registration_channel?: string
  currencies?: string[]
  can_upload?: boolean
  product?: StatementProduct
  identity_required?: boolean
  mapping_revision?: number
  community_csv?: boolean
  format_id?: string
  currency?: string
  statement_summary?: StatementSummary | null
  statement_error?: string
  existing_file?: UploadOriginal | null
  source_en?: string
  upload?: UploadPresentation
  id: string
  account_id?: string | null
  slot: string | null
  name: string

  kind: 'file' | 'api'

  source: string

  ext: string[]

  target: string | null

  uploaded: boolean | null
  file: UploadOriginal | null
}

export interface UploadMonthState {
  managed_sources?: import('./reconciliation').ManagedSource[]
  community_csv?: { formats: CommunityFormat[] }
  can_check_funding?: boolean
  month: string

  channels: UploadChannelRow[]

  api: UploadChannelRow[]

  unknown: UnknownFile[]

  missing: { channel: string; slot: string | null; label: string }[]

  skipped: { id: string; name: string; reason: string }[]

  complete: boolean

  enrichment: EnrichmentRow[]
}

export interface EnrichmentRow {
  name_en?: string
  source_en?: string
  upload?: UploadPresentation

  id: string
  name: string
  role: 'enrichment'
  kind: 'file'

  multi: boolean

  source: string
  ext: string[]

  enriches: string[]

  uploaded: boolean

  files: UploadOriginal[]
}

export interface JournalLine {
  voucher_ref?: import('./contracts/voucherReference').VoucherRef | null

  voucher: string

  line: number

  date: string

  channel: string

  payee: string

  narration: string

  payee_full?: string
  narration_full?: string

  cat: string

  l1: string

  l2: string

  acct: string

  dr: number | null

  dr_raw?: string | null

  cr: number | null
  cr_raw?: string | null
  ccy: string

  tags: string

  entry_id?: string | null

  reversal_pair?: string | null
}

export interface PolicyConflictBody {
  error: string
  reason: 'conflict'
  rev: string
  doc: PolicySnapshot
}
export interface DurableConflictBody {
  error: string
  reason: 'conflict'
  rev: string
  doc: DurablesSnapshot
}

export interface QuoteReview {
  review_id: string; symbol: string; quote: string; date: string; provider: string
  old_date: string; old_price: string; new_price: string; deviation: string
  can_accept: boolean; issued: boolean
}

export interface PricesRefreshResult {

  written: { symbol: string; date: string; price: string; ccy: string }[]

  skipped_same_day: { symbol: string; quote: string; date: string }[]

  warnings: {
    symbol: string; quote: string; old_date: string; old_price: string
    new_price: string; deviation: string; message: string
    review_id?: string
  }[]

  prices_as_of: string
}

export interface Rule {
  enabled?: boolean
  starter?: boolean

  index: number

  keywords: string[]

  account: string

  priority: number

  effective_from: string | null

  recorded_on: string | null

  learned_from: string | null
}

export interface RuleList {

  rev: string

  path: string
  count: number

  rules: Rule[]
}

export interface RuleDeleted {

  deleted: Rule

  rev: string

  count: number
}

export interface RuleConflictBody {
  error: string
  reason: 'conflict'
  rev: string
  detail: string
  rules: RuleList
}

interface RangeCell<V> {

  months: Record<string, V>
  total: V | null
}

interface RangeAmount { ccy: CcyDict; cny: number }

interface RangeRow extends RangeCell<RangeAmount> { label: string }

interface RangeGroup {
  group: string
  rows: RangeRow[]
  sub: RangeCell<RangeAmount>
}

interface RangeISGroup extends RangeCell<RangeAmount> {
  group: string
  detail: RangeRow[]
}

type CFRowKind =
  'opening' | 'flow' | 'net' | 'fx' | 'closing' | 'check' | 'unknown'

interface RangeCFRow extends RangeCell<RangeAmount> {
  label: string
  kind: CFRowKind
}

interface RangeMonth {
  m: string
  closed: boolean
  cutoff: string
  source: 'as_issued' | 'live'

  archive: string | null
  created_at: string | null
}

export interface StatementsRange {

  from: string
  to: string
  requested: { from: string; to: string }

  missing: string[]
  months: RangeMonth[]
  bs: {
    assets: RangeGroup[]
    liabs: RangeGroup[]
    a_total: RangeCell<RangeAmount>
    l_total: RangeCell<RangeAmount>
    equity: {
      opening: RangeCell<RangeAmount>
      pnl: RangeCell<RangeAmount>

      total: RangeCell<number>
    }
    check: RangeCell<number>

    total_note: string
  }
  is: {
    inc: RangeISGroup[]
    exp: RangeISGroup[]
    inc_total: RangeCell<number>
    exp_total: RangeCell<number>
    net: RangeCell<number>
  }
  cf: { rows: RangeCFRow[] }

  journal: { months: { m: string; rows: JournalLine[] }[] }

  rates: Record<string, CcyDict>
  rates_open: Record<string, CcyDict>
}

interface InvestRangeMonth {
  m: string
  closed: boolean
  issued: boolean
  ended: boolean

  as_of: string
}

export type InvestValuationIssue =
  | 'missing_price' | 'old_price' | 'missing_snapshot' | 'old_snapshot' | 'missing_fx' | 'old_fx'

interface InvestRangeCell extends InvestRealized {
  qty: string | null
  cost: number
  market_value: number | null
  unrealized: number | null
  price_as_of: string | null
  fx_as_of: string | null
  valuation_issue: InvestValuationIssue | null
}

interface InvestRangeRow {
  kind: 'lots' | 'balance'
  symbol: string
  account: string
  cost_ccy: string
  method: string | null
  months: Record<string, InvestRangeCell | null>
}

export interface InvestValuationGap {
  month: string; symbol: string; account: string; account_id: string; currency: string | null
  valuation_issue: InvestValuationIssue; as_of: string; observation: string | null; issued: boolean
}

interface InvestRangeTotals {
  market_value: number | null
  unrealized: number | null
  realized: number | null
  unvalued: number
  known_market_value?: number | null
  known_unrealized?: number | null
  known_realized?: number | null
}

export interface InvestRange {
  from: string
  to: string

  requested: { from: string; to: string }

  missing: string[]
  months: InvestRangeMonth[]
  holdings: {

    rows: InvestRangeRow[]
    totals: Record<string, InvestRangeTotals>
    valuation_gaps?: InvestValuationGap[]
  }
  returns: InvestReturns
  benchmark: InvestBenchmark | null
}

export type ExportTable = 'bs' | 'is' | 'cf' | 'equity' | 'balances' | 'rates' | 'journal' | 'registers'

export interface ExportInput {
  locale?: 'en'
  layout?: 'summary'
  basis?: 'current' | 'as_issued' | 'period_defaults'
  asof?: string

  month?: string

  range?: { from: string; to: string }
  tables: ExportTable[]

  save_to?: string
}

interface ExportSource {
  month: string
  source: 'as_issued' | 'live'
  as_issued: string | null
}

export interface ExportSaved {
  saved: true

  path: string
  months: string[]

  tables: ExportTable[]
  sheets: string[]
  sources: ExportSource[]
}

export interface ExportDownloaded {
  saved: false
  filename: string
  sheets: number
  months: string[]
}
