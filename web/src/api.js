// Request one month at a time so catch-up does not exceed the proxy timeout.
export async function ensureRankingMonths(months, { force = false, onProgress = () => {}, shouldContinue = () => true, fetcher = fetch } = {}) {
  const result = { ok: true, crawled: [], failed: [], cached: [], still_unavailable: [], ranking: null }
  for (const month of months) {
    if (!shouldContinue()) break
    onProgress(month)
    try {
      const response = await fetcher(`/api/ensure-ranking?months=${encodeURIComponent(month)}${force ? '&force=1' : ''}`, { cache: 'no-cache' })
      const data = await response.json()
      if (data.ranking) result.ranking = data.ranking
      for (const field of ['crawled', 'cached', 'still_unavailable']) result[field].push(...(data[field] || []))
      if (!response.ok || !data.ok) {
        result.failed.push(...(data.failed?.length ? data.failed : [{ month, error: data.error || `HTTP ${response.status}` }]))
      }
    } catch (error) {
      result.failed.push({ month, error: error.message })
    }
  }
  result.ok = result.failed.length === 0
  return result
}
