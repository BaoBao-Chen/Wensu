import { fileURLToPath, URL } from 'node:url'
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// 文溯 WenSu 前端构建配置
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  // 后端地址可通过 VITE_PROXY_TARGET 覆盖（后端换端口时不用改代码）
  const proxyTarget = env.VITE_PROXY_TARGET || 'http://127.0.0.1:8000'

  return {
    plugins: [react()],
    resolve: {
      alias: {
        '@': fileURLToPath(new URL('./src', import.meta.url)),
      },
    },
    server: {
      port: 5173,
      host: '127.0.0.1',
      proxy: {
        // 开发期浏览器不直连后端，统一走 /api 代理（契约 §0）
        '/api': {
          target: proxyTarget,
          changeOrigin: true,
        },
      },
    },
    build: {
      outDir: 'dist',
      sourcemap: false,
      chunkSizeWarningLimit: 1200,
    },
    // 后端以错误 cwd 启动时可能在工作区留下空的 data/ 目录；不要让它参与扫描/测试收集
    test: {
      exclude: ['node_modules/**', 'dist/**', 'data/**'],
    },
  }
})