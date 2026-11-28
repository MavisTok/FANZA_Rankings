import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import fs from 'node:fs'
import path from 'node:path'
import { spawn } from 'node:child_process'
import { fileURLToPath } from 'node:url'

const __dirname = fileURLToPath(new URL('.', import.meta.url))
const ROOT_DIR = path.resolve(__dirname, '..')
const DATA_DIR = path.resolve(__dirname, '..', 'data')
const CRAWLER_DIR = path.resolve(ROOT_DIR, 'crawler')
const MIME_TYPES = {
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.webp': 'image/webp',
  '.gif': 'image/gif'
}

function sendJson(res, status, body) {
  res.statusCode = status
  res.setHeader('Content-Type', 'application/json; charset=utf-8')
  res.setHeader('Cache-Control', 'no-cache')
  res.end(JSON.stringify(body))
}

function runCommand(command, args, options = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      cwd: options.cwd || ROOT_DIR,
      stdio: ['ignore', 'pipe', 'pipe']
    })
    let stdout = ''
    let stderr = ''
    child.stdout.on('data', chunk => {
      stdout += chunk.toString()
    })
    child.stderr.on('data', chunk => {
      stderr += chunk.toString()
    })
    child.on('error', reject)
    child.on('close', code => {
      if (code === 0) {
        resolve({ stdout, stderr })
        return
      }
      const err = new Error(`${command} ${args.join(' ')} failed with ${code}`)
      err.stdout = stdout
      err.stderr = stderr
      reject(err)
    })
  })
}

function parseMonths(value) {
  return String(value || '')
    .split(',')
    .map(month => month.trim())
    .filter(month => /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/.test(month))
    .filter((month, index, arr) => arr.indexOf(month) === index)
}

async function ensureRankingMonths(months, { force = false } = {}) {
  const args = ['api_server.py', '--months', months.join(',')]
  if (force) args.push('--force')
  const result = await runCommand(process.env.FANZA_PYTHON || 'python3', args, { cwd: CRAWLER_DIR })
  return JSON.parse(result.stdout)
}

// dev 模式下挂载 /data/ → 项目根的 data 目录，无需污染 public/dist
const serveDataPlugin = {
  name: 'serve-root-data',
  configureServer(server) {
    server.middlewares.use('/api/ensure-ranking', (req, res) => {
      const url = new URL(req.url || '/', 'http://127.0.0.1')
      const months = parseMonths(url.searchParams.get('months'))
      if (!months.length) {
        sendJson(res, 400, { ok: false, error: '缺少有效月份参数' })
        return
      }
      const force = url.searchParams.get('force') === '1'

      ensureRankingMonths(months, { force })
        .then(result => {
          sendJson(res, result.ok ? 200 : 500, result)
        })
        .catch(err => {
          sendJson(res, 500, {
            ok: false,
            error: err.stderr || err.message
          })
        })
    })

    server.middlewares.use('/data', (req, res, next) => {
      let reqPath
      try {
        reqPath = decodeURIComponent((req.url || '/').split('?')[0])
      } catch {
        res.statusCode = 400
        res.end('Invalid path')
        return
      }
      const filePath = path.join(DATA_DIR, reqPath)
      const relativePath = path.relative(DATA_DIR, filePath)
      if (relativePath.startsWith('..') || path.isAbsolute(relativePath)) return next()
      fs.stat(filePath, (err, stat) => {
        if (err || !stat.isFile()) return next()
        res.setHeader('Content-Type', MIME_TYPES[path.extname(filePath).toLowerCase()] || 'application/octet-stream')
        res.setHeader('Cache-Control', 'no-cache')
        res.setHeader('Access-Control-Allow-Origin', '*')
        fs.createReadStream(filePath).pipe(res)
      })
    })
  }
}

export default defineConfig({
  plugins: [vue(), serveDataPlugin],
  base: './',
  build: {
    outDir: 'dist',
    assetsDir: 'assets',
    sourcemap: false
  },
  server: {
    host: '127.0.0.1',
    port: 5173,
    fs: { allow: ['..'] }
  }
})
