import type { BalanceWriteResult, BookBalances, BookingState, OpeningBalanceRow, Decision, DurableDraftPreview, DurablePreviewDecision, GenesisState, QueueDoc, QueuePatched, PartyLiabilityCreated, RefundCandidatesResp, RuleDeleted, RuleList, RulePreview, SaveResult } from './types'
import { requestJson, writeJson } from './transport'
import type { VoucherRef } from './contracts/voucherReference'
import type { VoucherProjectionQuery } from './corrections'

export type N26TransferChoice = { voucher_ref: VoucherRef } | { voucher_ref: null; previous_peer: string }

export type DurablePreviewProjection = VoucherProjectionQuery & { locator: string }

export const queueApi = {

  queue: (m: string, includeClassified = false) =>
    requestJson<QueueDoc>(`/api/queue/${m}${includeClassified ? '?include_classified=1' : ''}`),

  n26TransferLink: (month: string, statementRevision: string, bankRowId: string, choice: N26TransferChoice) =>
    requestJson<{ ok: boolean; reextract: boolean }>(`/api/queue/${encodeURIComponent(month)}/n26-transfer-link`, {
      method: 'POST',
      body: JSON.stringify({ statement_revision: statementRevision, bank_row_id: bankRowId, ...choice }),
    }),

  refundCandidates: (m: string, id: string) => requestJson<RefundCandidatesResp>(
    `/api/queue/${encodeURIComponent(m)}/refund-candidates?entry_id=${encodeURIComponent(id)}`),

  durableDraftPreview: (
    month: string, entryId: string, decision: DurablePreviewDecision, signal: AbortSignal,
    projection?: DurablePreviewProjection
  ) => requestJson<DurableDraftPreview>(
    `/api/queue/${encodeURIComponent(month)}/durable-preview` +
    (projection ? '?' + new URLSearchParams({ ...projection }) : ''), {
      method: 'POST', body: JSON.stringify({ entry_id: entryId, decision }), signal
    }),

  patchQueue: (m: string, rev: string,
               decisions: Record<string, Decision | null>, includeClassified = false) =>
    writeJson<QueuePatched>(
      `/api/queue/${m}${includeClassified ? '?include_classified=1' : ''}`,
      { method: 'PATCH', body: JSON.stringify({ rev, decisions }) }, 'all'),

  putBalances: (m: string, rev: string, balances: Record<string, string | string[]>) =>
    writeJson<BalanceWriteResult>(
      `/api/queue/${m}/balances?view=balances`,
      { method: 'PUT', body: JSON.stringify({ rev, balances }) }, 'all'),

  rulePreview: (m: string, keywords: string[], account: string, excludeId?: string) =>
    requestJson<RulePreview>(`/api/queue/${m}/rule-preview`,
      { method: 'POST', body: JSON.stringify({ keywords, account, exclude_id: excludeId }) }),

  bookBalances: (m: string) =>
    requestJson<BookBalances>(`/api/queue/${m}/book-balances`),

  rules: () => requestJson<RuleList>('/api/rules'),

  createRule: (rule: { keyword: string; account: string } | { keywords: string[]; account: string }, rev: string) =>
    writeJson<RuleList>('/api/rules', { method: 'POST', body: JSON.stringify({ ...rule, rev }) }, 'all'),

  updateRule: (index: number, rule: { keywords: string[]; account: string }, rev: string) =>
    writeJson<RuleList>(`/api/rules/${index}`, { method: 'PATCH', body: JSON.stringify({ ...rule, rev }) }, 'all'),

  setRuleEnabled: (index: number, enabled: boolean, rev: string) =>
    writeJson<RuleList>(`/api/rules/${index}`, { method: 'PATCH', body: JSON.stringify({ enabled, rev }) }, 'all'),

  deleteRule: (index: number, rev: string) =>
    writeJson<RuleDeleted>(`/api/rules/${index}?rev=${encodeURIComponent(rev)}`,
      { method: 'DELETE' }, 'all'),

  booking: () => requestJson<BookingState>('/api/booking'),

  createPartyLiability: (payload: { name: string; note?: string }) =>
    writeJson<PartyLiabilityCreated>('/api/booking/party-liability',
      { method: 'POST', body: JSON.stringify(payload) }, 'all'),

  saveAccounts: (accounts: unknown[]) =>
    writeJson<SaveResult>('/api/booking/accounts',
      { method: 'POST', body: JSON.stringify({ accounts }) }, 'all'),

  saveOpening: (rows: OpeningBalanceRow[], opening_revision: string) =>
    writeJson<SaveResult>('/api/booking/opening',
      { method: 'POST', body: JSON.stringify({ rows, opening_revision }) }, 'all'),

  freezeGenesis: (month: string) =>
    writeJson<GenesisState>('/api/booking/genesis',
      { method: 'POST', body: JSON.stringify({ month }) }, 'all'),
}
