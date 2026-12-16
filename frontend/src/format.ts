import { asNumber, asRecord, asString, firstDefined } from './types'

export const CURRENCY_FALLBACK = 'USD'

export function formatMinor(
  value: unknown,
  currency = CURRENCY_FALLBACK,
  options: { showCode?: boolean; signed?: boolean } = {},
): string {
  if (value === undefined || value === null || value === '') return '--'
  const numeric = asNumber(value, Number.NaN)
  if (!Number.isFinite(numeric)) return '--'
  const normalizedCurrency = (currency || CURRENCY_FALLBACK).toUpperCase()
  const amount = numeric / 100
  try {
    const formatter = new Intl.NumberFormat('en-US', {
      style: options.showCode === false ? 'decimal' : 'currency',
      currency: normalizedCurrency,
      currencyDisplay: 'code',
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
      signDisplay: options.signed ? 'exceptZero' : 'auto',
    })
    return formatter.format(amount).replace(normalizedCurrency, normalizedCurrency)
  } catch {
    return `${amount.toFixed(2)} ${normalizedCurrency}`
  }
}

export function formatAmountValue(
  record: Record<string, unknown>,
  options: { defaultCurrency?: string; minorKeys?: string[]; amountKeys?: string[] } = {},
): string {
  const currency = asString(
    firstDefined(
      record.currency,
      record.currency_code,
      record.presentment_currency,
      record.payment_currency,
      record.settlement_currency,
      options.defaultCurrency,
    ),
    CURRENCY_FALLBACK,
  ).toUpperCase()
  for (const key of options.minorKeys ?? ['amount_minor', 'amount_cents', 'total_minor', 'refundable_minor']) {
    if (record[key] !== undefined && record[key] !== null) return formatMinor(record[key], currency)
  }
  for (const key of options.amountKeys ?? ['amount', 'total', 'refundable_amount']) {
    const value = record[key]
    if (typeof value === 'number' && Number.isInteger(value)) return formatMinor(value, currency)
    if (typeof value === 'string' && /^-?\d+(\.\d{2})$/.test(value.trim())) {
      const numeric = Number(value)
      try {
        return new Intl.NumberFormat('en-US', {
          style: 'currency',
          currency,
          currencyDisplay: 'code',
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        }).format(numeric)
      } catch {
        return `${numeric.toFixed(2)} ${currency}`
      }
    }
    if (value !== undefined && value !== null) return formatMinor(value, currency)
  }
  return '--'
}

export function formatDateTime(value: unknown): string {
  const raw = asString(value)
  if (!raw) return '--'
  const normalized = /^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}/.test(raw) && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(raw)
    ? `${raw.replace(' ', 'T')}Z`
    : raw
  const date = new Date(normalized)
  if (Number.isNaN(date.getTime())) return raw
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
  }).format(date)
}

export function formatDate(value: unknown): string {
  const raw = asString(value)
  if (!raw) return '--'
  const normalized = /^\d{4}-\d{2}-\d{2}/.test(raw) && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(raw)
    ? `${raw.replace(' ', 'T')}Z`
    : raw
  const date = new Date(normalized)
  if (Number.isNaN(date.getTime())) return raw
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(date)
}

export function formatDuration(value: unknown): string {
  if (value === undefined || value === null || value === '') return '--'
  const numeric = asNumber(value, Number.NaN)
  if (!Number.isFinite(numeric)) return asString(value)
  if (numeric < 1000) return `${Math.round(numeric)} ms`
  if (numeric < 60000) return `${(numeric / 1000).toFixed(numeric < 10000 ? 2 : 1)} s`
  return `${(numeric / 60000).toFixed(1)} min`
}

export function formatPercent(value: unknown, digits = 1): string {
  if (value === undefined || value === null || value === '') return '--'
  if (typeof value === 'string' && value.trim().endsWith('%')) return value
  const numeric = asNumber(value, Number.NaN)
  if (!Number.isFinite(numeric)) return '--'
  const percent = numeric <= 1 ? numeric * 100 : numeric
  return `${percent.toFixed(digits)}%`
}

export function formatNumber(value: unknown): string {
  if (value === undefined || value === null || value === '') return '--'
  const numeric = asNumber(value, Number.NaN)
  if (!Number.isFinite(numeric)) return asString(value)
  return new Intl.NumberFormat('zh-CN').format(numeric)
}

export function formatUsdCost(value: unknown): string {
  if (value === undefined || value === null || value === '') return '--'
  const numeric = asNumber(value, Number.NaN)
  if (!Number.isFinite(numeric)) return '--'
  const digits = Math.abs(numeric) >= 1 ? 2 : 4
  return `$${numeric.toFixed(digits)}`
}

export function humanizeKey(value: unknown): string {
  return asString(value)
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (char) => char.toUpperCase())
}

export function valueFrom(record: Record<string, unknown>, keys: string[], fallback = '--'): string {
  for (const key of keys) {
    const value = record[key]
    if (value !== undefined && value !== null && value !== '') {
      if (typeof value === 'object') {
        const nested = asRecord(value)
        return asString(firstDefined(nested.label, nested.name, nested.title, nested.reason, nested.message), fallback)
      }
      return asString(value, fallback)
    }
  }
  return fallback
}
