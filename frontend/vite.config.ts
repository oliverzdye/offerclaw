import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

const port = process.env.AUTOFINDER_TEST_PORT || '8000'

export default defineConfig({
  plugins: [react()],
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: `http://127.0.0.1:${port}`,
        changeOrigin: false,
      },
      '/ws': {
        target: `ws://127.0.0.1:${port}`,
        ws: true,
      },
    },
  },
})
