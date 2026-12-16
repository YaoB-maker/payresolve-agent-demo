import { useCallback, useEffect, useRef, useState } from 'react'
import { errorMessage } from './api'

interface UseLoadResult<T> {
  data: T | null
  error: string
  loading: boolean
  initialLoading: boolean
  refreshing: boolean
  reload: (silent?: boolean) => Promise<T | null>
  setData: React.Dispatch<React.SetStateAction<T | null>>
}

export function useLoad<T>(
  loader: () => Promise<T>,
  dependencies: React.DependencyList = [],
  options: { pollMs?: number } = {},
): UseLoadResult<T> {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [refreshing, setRefreshing] = useState(false)
  const loaderRef = useRef(loader)
  const mountedRef = useRef(true)
  const requestSequence = useRef(0)
  loaderRef.current = loader

  const run = useCallback(async (silent = false): Promise<T | null> => {
    const sequence = ++requestSequence.current
    if (!silent) setLoading(true)
    else setRefreshing(true)
    try {
      const result = await loaderRef.current()
      if (!mountedRef.current || sequence !== requestSequence.current) return null
      setData(result)
      setError('')
      return result
    } catch (caught) {
      if (!mountedRef.current || sequence !== requestSequence.current) return null
      setError(errorMessage(caught))
      return null
    } finally {
      if (mountedRef.current && sequence === requestSequence.current) {
        setLoading(false)
        setRefreshing(false)
      }
    }
  }, [])

  useEffect(() => {
    mountedRef.current = true
    setData(null)
    setError('')
    void run(false)
    return () => {
      mountedRef.current = false
    }
    // The caller supplies dependencies intentionally.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, dependencies)

  useEffect(() => {
    if (!options.pollMs) return undefined
    const timer = window.setInterval(() => {
      if (document.visibilityState === 'visible') void run(true)
    }, options.pollMs)
    return () => window.clearInterval(timer)
  }, [options.pollMs, run])

  return {
    data,
    error,
    loading,
    initialLoading: loading && data === null,
    refreshing,
    reload: run,
    setData,
  }
}
