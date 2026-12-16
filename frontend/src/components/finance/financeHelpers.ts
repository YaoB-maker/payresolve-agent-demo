import { asNumber, asRecord, asString, firstDefined, isRecord, type UnknownRecord } from '../../types'

export function payloadRecord(payload: unknown): UnknownRecord {
  if (!isRecord(payload)) return {}
  for (const key of ['data', 'result']) {
    if (isRecord(payload[key])) return payload[key] as UnknownRecord
  }
  return payload
}

export function extractList(payload: unknown, keys: string[]): UnknownRecord[] {
  if (Array.isArray(payload)) return payload.map((item) => (isRecord(item) ? item : { value: asString(item) }))
  if (!isRecord(payload)) return []
  for (const key of [...keys, 'items', 'records']) {
    const value = payload[key]
    if (Array.isArray(value)) return value.map((item) => (isRecord(item) ? item : { value: asString(item) }))
  }
  for (const containerKey of ['data', 'result']) {
    const container = payload[containerKey]
    if (Array.isArray(container)) return container.map((item) => (isRecord(item) ? item : { value: asString(item) }))
    if (isRecord(container)) {
      for (const key of [...keys, 'items', 'records']) {
        if (Array.isArray(container[key])) return (container[key] as unknown[]).map((item) => (isRecord(item) ? item : { value: asString(item) }))
      }
    }
  }
  return []
}

export function extractMappedList(payload: unknown, keys: string[]): UnknownRecord[] {
  const direct = extractList(payload, keys)
  if (direct.length > 0) return direct
  const root = payloadRecord(payload)
  for (const key of keys) {
    const value = root[key]
    if (isRecord(value)) {
      return Object.entries(value)
        .filter(([, entry]) => isRecord(entry))
        .map(([name, entry]) => ({ key: name, provider: name, ...asRecord(entry) }))
    }
  }
  if (isRecord(root.providers)) return extractMappedList(root.providers, ['providers'])
  if (isRecord(root.routes)) return extractMappedList(root.routes, ['routes'])
  return []
}

export function pickText(record: UnknownRecord, keys: string[], fallback = '--'): string {
  for (const key of keys) {
    const value = record[key]
    if (typeof value === 'string' && value.trim()) return value.trim()
    if (typeof value === 'number' && Number.isFinite(value)) return String(value)
    if (isRecord(value)) {
      const nested = asString(firstDefined(value.label, value.name, value.title, value.code, value.status))
      if (nested) return nested
    }
  }
  return fallback
}

export function pickNumber(record: UnknownRecord, keys: string[]): number | undefined {
  for (const key of keys) {
    const value = record[key]
    if (typeof value === 'number' && Number.isFinite(value)) return value
    if (typeof value === 'string' && value.trim() !== '') {
      const parsed = Number(value)
      if (Number.isFinite(parsed)) return parsed
    }
  }
  return undefined
}

export function pickBoolean(record: UnknownRecord, keys: string[]): boolean | undefined {
  for (const key of keys) {
    const value = record[key]
    if (typeof value === 'boolean') return value
    if (typeof value === 'string') {
      const normalized = value.toLowerCase()
      if (['true', 'yes', 'enabled', 'supported', 'active'].includes(normalized)) return true
      if (['false', 'no', 'disabled', 'unsupported', 'inactive'].includes(normalized)) return false
    }
  }
  return undefined
}

export function pickArray(record: UnknownRecord, keys: string[]): unknown[] {
  for (const key of keys) {
    if (Array.isArray(record[key])) return record[key] as unknown[]
  }
  return []
}

export function pickRecord(record: UnknownRecord, keys: string[]): UnknownRecord {
  for (const key of keys) {
    if (isRecord(record[key])) return record[key] as UnknownRecord
  }
  return {}
}

export function stringifySummary(value: unknown): string {
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map((item) => stringifySummary(item)).join('；')
  if (isRecord(value)) {
    return Object.entries(value)
      .filter(([, entry]) => entry !== undefined && entry !== null && entry !== '')
      .map(([key, entry]) => `${key.replace(/[_-]+/g, ' ')}: ${typeof entry === 'object' ? JSON.stringify(entry) : String(entry)}`)
      .join('；')
  }
  return '--'
}

export function countDistinct(rows: UnknownRecord[], keys: string[]): number {
  const set = new Set<string>()
  for (const row of rows) {
    const value = pickText(row, keys, '')
    if (value) set.add(value)
  }
  return set.size
}

export function sumMinor(rows: UnknownRecord[], keys: string[]): number | undefined {
  let total = 0
  let found = false
  for (const row of rows) {
    const value = pickNumber(row, keys)
    if (value !== undefined) {
      total += value
      found = true
    }
  }
  return found ? total : undefined
}

export function providerLookupKey(record: UnknownRecord): string {
  return pickText(record, ['key', 'provider', 'name', 'display_name', 'id', 'code'], '').toLowerCase()
}

export function capabilityState(provider: UnknownRecord, names: string[]): boolean | 'conditional' | null {
  const capabilities = provider.capabilities
  if (Array.isArray(capabilities)) {
    const normalized = capabilities.map((entry) => {
      if (typeof entry === 'string') return entry.toLowerCase()
      const record = asRecord(entry)
      return pickText(record, ['name', 'key', 'capability', 'type', 'label'], '').toLowerCase()
    })
    return names.some((name) => normalized.some((entry) => entry === name || entry.includes(name)))
  }
  if (isRecord(capabilities)) {
    for (const name of names) {
      const raw = capabilities[name]
      if (typeof raw === 'boolean') return raw
      if (typeof raw === 'string') {
        const value = raw.toLowerCase()
        if (['yes', 'true', 'supported', 'enabled', 'available', 'verified'].includes(value)) return true
        if (['no', 'false', 'unsupported', 'disabled', 'unavailable'].includes(value)) return false
        if (['conditional', 'partial', 'requires_verification', 'unverified', 'untested'].includes(value)) return 'conditional'
      }
      if (isRecord(raw)) {
        return pickBoolean(raw, ['supported', 'enabled', 'available']) ?? true
      }
    }
    return null
  }
  for (const name of names) {
    const value = provider[name]
    if (typeof value === 'boolean') return value
    if (Array.isArray(value)) return value.length > 0
    if (isRecord(value)) return pickBoolean(value, ['supported', 'enabled', 'available']) ?? null
  }
  return null
}

export function currencyOf(record: UnknownRecord, fallback = 'USD'): string {
  return pickText(
    record,
    [
      'currency',
      'currency_code',
      'presentment_currency',
      'payment_currency',
      'settlement_currency',
      'reporting_currency',
      'report_currency',
    ],
    fallback,
  ).toUpperCase()
}
