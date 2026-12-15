import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  // Vite DevTools only during development
  devtools: {
    apply: 'serve',
  },

  plugins: [
    react(),
    tailwindcss(),
  ],

  // Backend proxy
  server: {
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8080',
        changeOrigin: true,
      },
    },
  },
})