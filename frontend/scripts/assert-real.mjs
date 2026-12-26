/**
 * 构建期门禁：正式构建必须运行在 real 接口模式，禁止 mock 产物进入答辩。
 * 读取顺序：环境变量 VITE_API_MODE → .env 文件 → 缺省 mock。
 * 非 real 时直接退出非零并打印中文原因，不继续执行 vite build。
 */
import { existsSync, readFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const root = join(dirname(fileURLToPath(import.meta.url)), '..')

function loadDotEnv() {
  const file = join(root, '.env')
  if (!existsSync(file)) return {}
  const out = {}
  for (const line of readFileSync(file, 'utf8').split(/\r?\n/)) {
    const match = /^\s*([A-Z0-9_]+)\s*=\s*(.*?)\s*$/.exec(line)
    if (match) out[match[1]] = match[2].replace(/^["']|["']$/g, '')
  }
  return out
}

const dotEnv = loadDotEnv()
const mode = process.env.VITE_API_MODE ?? dotEnv.VITE_API_MODE ?? 'mock'

if (mode !== 'real') {
  console.error('')
  console.error('✗ 构建中止：当前 API 模式为「' + mode + '」，正式构建必须为 real。')
  console.error('  原因：前端零 mock，mock 模式不提供演示文档、统计数字或模拟问答流；')
  console.error('  请先设置环境变量 VITE_API_MODE=real 再执行构建。')
  console.error('  PowerShell：$env:VITE_API_MODE=\'real\'; pnpm build')
  console.error('')
  process.exit(1)
}
