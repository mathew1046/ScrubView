import react from "@vitejs/plugin-react";
import { viteCommonjs } from "@originjs/vite-plugin-commonjs";
import { defineConfig } from "vite";

const apiProxy = { "/api": "http://127.0.0.1:8000" };

export default defineConfig({
  plugins: [react(), viteCommonjs()],
  resolve: {
    // vtk's XML writer imports EventEmitter when Cornerstone loads.
    alias: [{ find: /^events$/, replacement: "events/" }],
    dedupe: ["@cornerstonejs/core", "@cornerstonejs/metadata"],
  },
  optimizeDeps: {
    exclude: ["@cornerstonejs/dicom-image-loader"],
    // Both the optimized core and the worker-aware loader must use one metadata store.
    include: ["@cornerstonejs/core", "@cornerstonejs/metadata", "dicom-parser"],
  },
  worker: { format: "es" },
  server: { proxy: apiProxy },
  preview: { proxy: apiProxy },
});
