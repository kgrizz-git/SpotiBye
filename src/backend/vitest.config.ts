import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    environment: 'node',
    globals: true,
    setupFiles: ['./tests/setup.ts'],
    // Undo vi.stubGlobal (e.g. fetch) after each test so stubs cannot leak.
    unstubGlobals: true,
    typecheck: {
      enabled: true,
      checker: 'tsc',
      include: ['tests/**/*.test.ts'],
      exclude: ['**/node_modules/**'],
      tsconfig: './tsconfig.json',
    },
    coverage: {
      reporter: ['text', 'lcov'],
      // Sources sit at the backend root, not under src/. Include everything
      // and exclude non-source, so new source folders are counted by default.
      include: ['**/*.ts'],
      exclude: ['tests/**', 'coverage/**', 'scripts/**', 'docs/**', '*.config.ts'],
    },
  },
});
