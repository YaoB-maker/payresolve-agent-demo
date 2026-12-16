import {
  ArrowLeftRight,
  Banknote,
  BookOpenCheck,
  CheckCircle2,
  Coins,
  FileStack,
  Landmark,
  LockKeyhole,
  ReceiptText,
  Scale,
  Search,
  TrendingUp,
  WalletCards,
} from 'lucide-react'
import { useMemo, useState } from 'react'
import { asRecord, firstDefined, isRecord, type UnknownRecord } from '../../types'
import { formatDate, formatDateTime, formatMinor, formatNumber } from '../../format'
import { EmptyState, ErrorBlock, KeyValue, MetricCard, Panel, PanelHeader, SearchInput, StatusBadge } from '../ui'
import {
  countDistinct,
  currencyOf,
  extractList,
  pickArray,
  pickBoolean,
  pickNumber,
  pickRecord,
  pickText,
  payloadRecord,
} from './financeHelpers'

function currencyBalances(entries: UnknownRecord[]): {
  balanced: boolean | null
  rows: { currency: string; debit: number; credit: number; balanced: boolean }[]
} {
  const totals = new Map<string, { debit: number; credit: number; found: boolean }>()
  for (const entry of entries) {
    const currency = currencyOf(entry)
    const current = totals.get(currency) ?? { debit: 0, credit: 0, found: false }
    const explicitDebit = pickNumber(entry, ['debit_minor', 'debit', 'debit_amount_minor'])
    const explicitCredit = pickNumber(entry, ['credit_minor', 'credit', 'credit_amount_minor'])
    const side = pickText(entry, ['side', 'direction'], '').toLowerCase()
    const amount = pickNumber(entry, ['amount_minor', 'amount'])
    const debit = explicitDebit ?? (side === 'debit' && amount !== undefined ? amount : undefined)
    const credit = explicitCredit ?? (side === 'credit' && amount !== undefined ? amount : undefined)
    if (debit !== undefined) {
      current.debit += debit
      current.found = true
    }
    if (credit !== undefined) {
      current.credit += credit
      current.found = true
    }
    totals.set(currency, current)
  }
  const rows = Array.from(totals.entries())
    .filter(([, value]) => value.found)
    .map(([currency, value]) => ({
      currency,
      debit: value.debit,
      credit: value.credit,
      balanced: value.debit === value.credit,
    }))
  return {
    balanced: rows.length ? rows.every((row) => row.balanced) : null,
    rows,
  }
}

export function LedgerTab({
  payload,
  error,
  onRetry,
}: {
  payload: unknown
  error?: string
  onRetry: () => void
}) {
  const [search, setSearch] = useState('')
  const [entryType, setEntryType] = useState('all')
  const root = useMemo(() => payloadRecord(payload), [payload])
  const entries = useMemo(
    () => extractList(payload, ['entries', 'journal_entries', 'ledger_entries', 'lines', 'journals', 'vouchers']),
    [payload],
  )
  const settlements = useMemo(
    () => extractList(payload, ['settlements', 'settlement_batches', 'batches']),
    [payload],
  )
  const summary = useMemo(
    () => pickRecord(root, ['summary', 'stats', 'ledger_summary']),
    [root],
  )

  const balanceResult = useMemo(() => currencyBalances(entries), [entries])
  const explicitBalanced = pickBoolean(summary, ['balanced', 'is_balanced', 'ledger_balanced']) ??
    pickBoolean(root, ['balanced', 'is_balanced', 'ledger_balanced'])
  const balanced = explicitBalanced ?? balanceResult.balanced
  const currencies = countDistinct(entries, ['currency', 'currency_code', 'settlement_currency'])
  const batchCount = settlements.length || countDistinct(entries, ['settlement_batch', 'batch_id', 'settlement_id'])
  const differentialRows = balanceResult.rows.filter((row) => !row.balanced)
  const filteredEntries = useMemo(() => {
    const keyword = search.trim().toLowerCase()
    return entries.filter((entry) => {
      const entryCategory = pickText(entry, ['entry_type', 'type', 'event_type', 'transaction_type', 'account_type'], '')
      if (entryType !== 'all' && entryCategory !== entryType) return false
      if (!keyword) return true
      return JSON.stringify(entry).toLowerCase().includes(keyword)
    })
  }, [entries, entryType, search])
  const entryTypes = Array.from(
    new Set(entries.map((entry) => pickText(entry, ['entry_type', 'type', 'event_type', 'transaction_type', 'account_type'], '')).filter(Boolean)),
  )

  const accountRows = useMemo(() => {
    const direct = extractList(payload, ['accounts', 'balances', 'account_balances'])
    if (direct.length > 0) return direct
    const rawAccounts = root.accounts
    if (!isRecord(rawAccounts)) return []
    return Object.entries(rawAccounts).map(([key, value]) => {
      const record = asRecord(value)
      const separator = key.indexOf(':')
      const keyCurrency = separator > 0 ? key.slice(0, separator) : ''
      const keyAccount = separator > 0 ? key.slice(separator + 1) : key
      return {
        ...record,
        id: key,
        currency: pickText(record, ['currency', 'currency_code'], keyCurrency),
        account: pickText(record, ['account', 'account_code', 'account_name'], keyAccount),
      }
    })
  }, [payload, root])

  return (
    <div className="tab-stack">
      <div className="ledger-principle-strip">
        <div><LockKeyhole size={16} /><span><strong>只追加</strong> 历史分录不可修改或删除</span></div>
        <div><Scale size={16} /><span><strong>同币种借贷平衡</strong> 最小货币单位精确核对</span></div>
        <div><FileStack size={16} /><span><strong>冲正与补偿</strong> 退款、拒付、差异均以新分录表达</span></div>
      </div>

      <div className="metrics-grid metrics-grid-4">
        <MetricCard
          label="复式账本状态"
          value={balanced === true ? '借贷平衡' : balanced === false ? '存在差异' : '--'}
          hint={differentialRows.length ? `${differentialRows.length} 个币种不平衡` : '按币种核对全部借贷分录'}
          icon={<BookOpenCheck size={18} />}
          tone={balanced === false ? 'danger' : balanced === true ? 'success' : 'neutral'}
        />
        <MetricCard
          label="不可变分录"
          value={formatNumber(entries.length)}
          hint={`${currencies || '--'} 个币种 · 仅追加记录`}
          icon={<ReceiptText size={18} />}
          tone="info"
        />
        <MetricCard
          label="结算批次"
          value={formatNumber(batchCount || '--')}
          hint="支付币 / 结算币 / 报告币分离"
          icon={<Landmark size={18} />}
          tone="teal"
        />
        <MetricCard
          label="记账科目"
          value={accountRows.length || '--'}
          hint={accountRows.length ? '含渠道清算、手续费与汇兑科目' : '科目余额明细未返回'}
          icon={<WalletCards size={18} />}
          tone="violet"
        />
      </div>

      {error && <ErrorBlock title="账本数据读取失败" message={error} onRetry={onRetry} />}

      {balanced === false && (
        <div className="inline-notice tone-danger" role="alert">
          <StatusBadge status="UNBALANCED" label="借贷不平衡" tone="danger" />
          <div>
            <strong>检测到账本借贷差异</strong>
            <p>账本不允许修改或删除历史分录；请到对账中心人工审阅差异并生成补偿任务。</p>
          </div>
        </div>
      )}

      {balanceResult.rows.length > 0 && (
        <div className="currency-balance-row">
          {balanceResult.rows.map((row) => (
            <div className={`currency-balance-card${row.balanced ? '' : ' is-unbalanced'}`} key={row.currency}>
              <div className="currency-balance-head">
                <span className="currency-code">{row.currency}</span>
                <StatusBadge status={row.balanced ? 'BALANCED' : 'UNBALANCED'} label={row.balanced ? '借贷平衡' : '借贷不平'} subtle />
              </div>
              <div className="currency-balance-values">
                <span>借 <strong className="mono">{formatMinor(row.debit, row.currency)}</strong></span>
                <ArrowLeftRight size={13} />
                <span>贷 <strong className="mono">{formatMinor(row.credit, row.currency)}</strong></span>
              </div>
              {!row.balanced && (
                <div className="currency-diff">差额 <strong className="mono">{formatMinor(row.debit - row.credit, row.currency)}</strong></div>
              )}
            </div>
          ))}
        </div>
      )}

      <Panel>
        <PanelHeader
          eyebrow="DOUBLE-ENTRY JOURNAL"
          title="复式账本分录"
          description="每个凭证在同一币种内借贷平衡，退款、拒付与差异通过新的冲正或补偿分录追加。"
          actions={
            <div className="panel-filters">
              <select
                className="compact-select"
                aria-label="按分录类型筛选"
                value={entryType}
                onChange={(event) => setEntryType(event.target.value)}
              >
                <option value="all">全部类型</option>
                {entryTypes.map((type) => <option value={type} key={type}>{type}</option>)}
              </select>
              <SearchInput value={search} onChange={setSearch} placeholder="搜索凭证、科目、支付或批次…" label="搜索账本" />
            </div>
          }
        />
        {!entries.length ? (
          <EmptyState
            title="暂无账本分录"
            description={error ? '账本接口读取失败。' : '支付捕获、退款、拒付或结算发生后，分录会追加到这里。'}
            icon={<BookOpenCheck size={22} />}
          />
        ) : (
          <div className="table-scroll">
            <table className="data-table dense-table ledger-table">
              <thead>
                <tr>
                  <th>记账时间 / 凭证</th>
                  <th>科目</th>
                  <th>摘要与关联对象</th>
                  <th className="align-right">借记</th>
                  <th className="align-right">贷记</th>
                  <th>币种</th>
                  <th>结算批次</th>
                </tr>
              </thead>
              <tbody>
                {filteredEntries.map((entry, index) => {
                  const currency = currencyOf(entry)
                  const explicitDebit = pickNumber(entry, ['debit_minor', 'debit', 'debit_amount_minor'])
                  const explicitCredit = pickNumber(entry, ['credit_minor', 'credit', 'credit_amount_minor'])
                  const side = pickText(entry, ['side', 'direction'], '').toLowerCase()
                  const amount = pickNumber(entry, ['amount_minor', 'amount'])
                  const debit = explicitDebit ?? (side === 'debit' && amount !== undefined ? amount : undefined)
                  const credit = explicitCredit ?? (side === 'credit' && amount !== undefined ? amount : undefined)
                  const entryId = pickText(entry, ['id', 'entry_id', 'journal_id', 'voucher_id', 'ledger_entry_id'], `entry-${index}`)
                  const voucher = pickText(entry, ['voucher_id', 'journal_id', 'entry_group_id'], '')
                  return (
                    <tr key={entryId}>
                      <td>
                        <div className="tabular">{formatDateTime(firstDefined(entry.posted_at, entry.created_at, entry.entry_date))}</div>
                        <div className="table-secondary mono">{voucher || entryId}</div>
                      </td>
                      <td>
                        <div className="table-primary">{pickText(entry, ['account_name', 'account', 'ledger_account', 'account_code'], '--')}</div>
                        <div className="table-secondary">
                          {pickText(entry, ['entry_type', 'type', 'event_type', 'transaction_type'], '--')}
                          {side ? ` · ${side === 'debit' ? '借记' : side === 'credit' ? '贷记' : side}` : ''}
                        </div>
                      </td>
                      <td>
                        <div>{pickText(entry, ['description', 'memo', 'summary', 'narration'], '--')}</div>
                        <div className="table-secondary mono">
                          {[pickText(entry, ['payment_id'], ''), pickText(entry, ['refund_id'], ''), pickText(entry, ['dispute_id'], ''), pickText(entry, ['order_id'], ''), pickText(entry, ['reference_id'], '')]
                            .filter(Boolean)
                            .join(' · ') || pickText(entry, ['reference', 'ref_id'], '--')}
                        </div>
                      </td>
                      <td className="align-right mono">{debit !== undefined ? formatMinor(debit, currency) : '--'}</td>
                      <td className="align-right mono">{credit !== undefined ? formatMinor(credit, currency) : '--'}</td>
                      <td><span className="currency-pill">{currency}</span></td>
                      <td className="mono">{pickText(entry, ['settlement_batch', 'batch_id', 'settlement_id'], '--')}</td>
                    </tr>
                  )
                })}
                {filteredEntries.length === 0 && (
                  <tr><td colSpan={7}><div className="table-empty">没有匹配当前筛选条件的账本分录。</div></td></tr>
                )}
              </tbody>
            </table>
          </div>
        )}
      </Panel>

      <div className="finance-two-col equal-columns">
        <Panel>
          <PanelHeader
            eyebrow="MULTI-CURRENCY SETTLEMENT"
            title="多币种结算与换汇快照"
            description="兑换方向、汇率、费用、净额与汇兑差异均按批次保存，同一金额不得重复换汇。"
            actions={<span className="count-pill">{settlements.length} 个批次</span>}
          />
          {!settlements.length ? (
            <EmptyState
              title="暂无结算批次"
              description="生成结算文件或运行跨境电商结算场景后，将显示换汇方向和净额快照。"
              icon={<Coins size={22} />}
            />
          ) : (
            <div className="settlement-list">
              {settlements.map((settlement, index) => {
                const paymentCurrency = pickText(
                  settlement,
                  ['payment_currency', 'presentment_currency', 'original_currency'],
                  currencyOf(settlement),
                ).toUpperCase()
                const settlementCurrency = pickText(
                  settlement,
                  ['settlement_currency', 'settle_currency', 'payout_currency'],
                  paymentCurrency,
                ).toUpperCase()
                const reportCurrency = pickText(
                  settlement,
                  ['reporting_currency', 'report_currency', 'book_currency'],
                  '--',
                ).toUpperCase()
                const gross = pickNumber(settlement, ['gross_original_minor', 'gross_amount_minor', 'amount_minor', 'gross_minor'])
                const fee = pickNumber(settlement, ['fee_minor', 'fees_minor', 'processing_fee_minor'])
                const net = pickNumber(settlement, ['net_amount_minor', 'net_minor', 'payout_minor'])
                const fxRate = pickNumber(settlement, ['exchange_rate', 'fx_rate', 'rate'])
                const fxDiff = pickNumber(settlement, ['fx_difference_minor', 'exchange_difference_minor', 'rounding_difference_minor'])
                return (
                  <article className="settlement-card" key={pickText(settlement, ['id', 'settlement_id', 'batch_id'], `settlement-${index}`)}>
                    <div className="settlement-card-head">
                      <div>
                        <span className="eyebrow">SETTLEMENT BATCH</span>
                        <strong className="mono">{pickText(settlement, ['settlement_id', 'batch_id', 'id'], '--')}</strong>
                      </div>
                      <StatusBadge status={pickText(settlement, ['status', 'state'], 'pending')} subtle />
                    </div>
                    <div className="currency-flow">
                      <span>{paymentCurrency}</span>
                      <ArrowLeftRight size={14} />
                      <span>{settlementCurrency}</span>
                      {reportCurrency !== '--' && (
                        <>
                          <span className="flow-arrow">→</span>
                          <span className="report-currency">{reportCurrency}</span>
                        </>
                      )}
                    </div>
                    <dl className="settlement-grid">
                      <KeyValue label="支付金额">{gross !== undefined ? formatMinor(gross, paymentCurrency) : '--'}</KeyValue>
                      <KeyValue label="手续费">{fee !== undefined ? formatMinor(fee, settlementCurrency) : '--'}</KeyValue>
                      <KeyValue label="汇率快照" mono>{fxRate !== undefined ? fxRate : '--'}</KeyValue>
                      <KeyValue label="结算净额">{net !== undefined ? formatMinor(net, settlementCurrency) : '--'}</KeyValue>
                      <KeyValue label="汇兑 / 舍入差异">{fxDiff !== undefined ? formatMinor(fxDiff, reportCurrency === '--' ? settlementCurrency : reportCurrency) : '--'}</KeyValue>
                      <KeyValue label="渠道 / 日期">
                        {pickText(settlement, ['provider', 'channel'], '--')} · {formatDate(firstDefined(settlement.settled_at, settlement.settlement_date, settlement.created_at))}
                      </KeyValue>
                    </dl>
                  </article>
                )
              })}
            </div>
          )}
        </Panel>

        <Panel>
          <PanelHeader
            eyebrow="ACCOUNT BALANCES"
            title="科目余额与试算"
            description="已记账分录按科目与币种聚合，供人工核对。"
            actions={<span className="count-pill">{accountRows.length} 个科目</span>}
          />
          {!accountRows.length ? (
            <EmptyState
              title="暂无科目余额"
              description="账本接口未返回单独余额列表时，可从上方的分录与币种平衡卡核对。"
              icon={<WalletCards size={22} />}
            />
          ) : (
            <div className="table-scroll">
              <table className="data-table dense-table">
                <thead>
                  <tr>
                    <th>科目</th>
                    <th>币种</th>
                    <th className="align-right">借方发生</th>
                    <th className="align-right">贷方发生</th>
                    <th className="align-right">余额</th>
                  </tr>
                </thead>
                <tbody>
                  {accountRows.map((account, index) => {
                    const currency = currencyOf(account)
                    const debit = pickNumber(account, ['debit_minor', 'debit_total_minor', 'debit'])
                    const credit = pickNumber(account, ['credit_minor', 'credit_total_minor', 'credit'])
                    const balance = pickNumber(account, ['balance_minor', 'net_balance_minor', 'balance'])
                    return (
                      <tr key={pickText(account, ['id', 'account', 'account_code'], `account-${index}`)}>
                        <td>
                          <div className="table-primary">{pickText(account, ['account_name', 'name', 'account'], '--')}</div>
                          <div className="table-secondary mono">{pickText(account, ['account_code', 'code'], '--')}</div>
                        </td>
                        <td><span className="currency-pill">{currency}</span></td>
                        <td className="align-right mono">{debit !== undefined ? formatMinor(debit, currency) : '--'}</td>
                        <td className="align-right mono">{credit !== undefined ? formatMinor(credit, currency) : '--'}</td>
                        <td className="align-right mono">{balance !== undefined ? formatMinor(balance, currency) : '--'}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      </div>
    </div>
  )
}
