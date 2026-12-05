import { build } from "esbuild";

// Classic scripts work both on localhost and on a USB drive opened via file://.
await build({
  entryPoints: { home: "src/home.jsx", demo: "src/demo.jsx" },
  outdir: "dist",
  entryNames: "[name]",
  bundle: true,
  minify: true,
  legalComments: "eof",
  format: "iife",
  target: ["es2020"],
  jsx: "automatic",
  define: { "process.env.NODE_ENV": '"production"' },
});
