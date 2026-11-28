import test from 'node:test'
import assert from 'node:assert/strict'
import { ensureRankingMonths } from './api.js'

test('catch-up requests one month at a time and retains partial success', async () => {
  const urls = []
  const result = await ensureRankingMonths(['2026-05', '2026-06', '2026-07'], {
    force: true,
    fetcher: async url => {
      urls.push(url)
      const month = new URL(url, 'https://example.test').searchParams.get('months')
      if (month === '2026-06') return { ok: false, status: 500, json: async () => ({ ok: false, failed: [{ month, error: 'offline' }] }) }
      return { ok: true, json: async () => ({ ok: true, crawled: [month], ranking: { latest: month } }) }
    }
  })
  assert.equal(urls.length, 3)
  assert.ok(urls.every(url => url.endsWith('&force=1') && !url.includes('%2C')))
  assert.equal(result.ok, false)
  assert.deepEqual(result.crawled, ['2026-05', '2026-07'])
  assert.deepEqual(result.failed, [{ month: '2026-06', error: 'offline' }])
  assert.deepEqual(result.ranking, { latest: '2026-07' })
})

test('network failure is associated with its month without losing subsequent updates', async () => {
  let count = 0
  const result = await ensureRankingMonths(['2026-05', '2026-06'], {
    fetcher: async () => {
      if (count++ === 0) throw new Error('network error')
      return { ok: true, json: async () => ({ ok: true, cached: ['2026-06'] }) }
    }
  })
  assert.deepEqual(result.failed, [{ month: '2026-05', error: 'network error' }])
  assert.deepEqual(result.cached, ['2026-06'])
})
