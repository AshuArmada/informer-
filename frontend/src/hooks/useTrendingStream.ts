import { useEffect, useRef, useState } from 'react'
import { api, type TrendingResponse } from '@/lib/api'

export type StreamStatus = 'connecting' | 'open' | 'error'

export function useTrendingStream(
  onMessage: (data: TrendingResponse) => void,
  options?: { usePolling?: boolean },
) {
  const [status, setStatus] = useState<StreamStatus>('connecting')
  const onMessageRef = useRef(onMessage)
  onMessageRef.current = onMessage
  const usePolling = options?.usePolling ?? false

  useEffect(() => {
    if (usePolling) {
      let active = true
      const poll = async () => {
        try {
          const payload = await api.getTrending()
          if (!active) return
          setStatus('open')
          onMessageRef.current(payload)
        } catch {
          if (active) setStatus('error')
        }
      }
      const id = window.setInterval(poll, 60_000)
      setStatus('open')
      return () => {
        active = false
        window.clearInterval(id)
      }
    }

    const source = new EventSource('/api/stream')

    source.addEventListener('trending', (event) => {
      setStatus('open')
      try {
        const payload = JSON.parse((event as MessageEvent).data) as TrendingResponse
        onMessageRef.current(payload)
      } catch {
        // Ignore a malformed frame; the next one will arrive shortly.
      }
    })

    source.onopen = () => setStatus('open')
    source.onerror = () => setStatus('error') // EventSource auto-reconnects on its own.

    return () => source.close()
  }, [usePolling])

  return { status }
}
