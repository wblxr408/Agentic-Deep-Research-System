import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replace(/\\/g, '/')
          if (normalized.includes('/node_modules/')) {
            if (
              normalized.includes('/node_modules/react/') ||
              normalized.includes('/node_modules/react-dom/') ||
              normalized.includes('/node_modules/scheduler/')
            ) {
              return 'vendor-react'
            }
            if (normalized.includes('/node_modules/@tanstack/')) {
              return 'vendor-query'
            }
            if (
              normalized.includes('/node_modules/react-syntax-highlighter/') ||
              normalized.includes('/node_modules/refractor/') ||
              normalized.includes('/node_modules/prismjs/')
            ) {
              return 'vendor-prism'
            }
            if (
              normalized.includes('/node_modules/react-markdown/') ||
              normalized.includes('/node_modules/remark-') ||
              normalized.includes('/node_modules/rehype-') ||
              normalized.includes('/node_modules/unified/') ||
              normalized.includes('/node_modules/micromark') ||
              normalized.includes('/node_modules/mdast-') ||
              normalized.includes('/node_modules/hast-') ||
              normalized.includes('/node_modules/unist-')
            ) {
              return 'vendor-markdown'
            }
          }
          // Bundle all lazily-imported English locale modules into a single on-demand chunk
          // while keeping lightweight system.ts in the main bundle.
          if (normalized.includes('/src/locales/') && !normalized.endsWith('/src/locales/system.ts')) {
            return 'locale-en'
          }
          return undefined
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
})
