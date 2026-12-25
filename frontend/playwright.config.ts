import { defineConfig, devices } from '@playwright/test'

const frontendPort = 4173
const backendPort = 18473

export default defineConfig({
  testDir: './tests/e2e',
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 2 : 0,
  workers: 1,
  reporter: [['list'], ['html', { open: 'never' }]],
  use: {
    baseURL: `http://127.0.0.1:${frontendPort}`,
    trace: 'on-first-retry',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  webServer: [
    {
      command: `python3 tests/test_server.py ${backendPort}`,
      url: `http://127.0.0.1:${backendPort}/api/auth/me`,
      cwd: '..',
      timeout: 120000,
      reuseExistingServer: false,
    },
    {
      env: { AUTOFINDER_TEST_PORT: String(backendPort) },
      command: `npm run dev -- --host 127.0.0.1 --port ${frontendPort} --strictPort`,
      url: `http://127.0.0.1:${frontendPort}/dashboard`,
      cwd: '.',
      timeout: 120000,
      reuseExistingServer: false,
    },
  ],
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'], channel: 'chrome' },
    },
  ],
})
