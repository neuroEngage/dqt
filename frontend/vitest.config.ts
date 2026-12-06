import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    globals: true,
    environment: "happy-dom",
    environmentOptions: {
      happyDOM: {
        url: "http://localhost",
      },
    },
    setupFiles: "./src/test/setup.ts",
    css: true,
  },
});
