// Runs the generated specs that eval/run_eval.py writes to SPEC_DIR, as they are: no base URL, no retries.
// Generous timeouts: free demo sites can take most of a minute to wake up (eval/run_eval.py also visits first).
import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: process.env.SPEC_DIR || './specs',
  testMatch: '**/*.spec.ts',
  timeout: 90_000,
  retries: 0,
  workers: 2,
  reporter: [['json']],
  use: { headless: true, browserName: 'chromium', navigationTimeout: 60_000, actionTimeout: 15_000 },
});
