// SPDX-License-Identifier: Apache-2.0
// Render formulas for a paper-companion site with KaTeX (https://katex.org, MIT licence), as
// MathML only: the pages then need no KaTeX stylesheet, no fonts and no inline styles.
// Usage: node katex.mjs <node_modules directory> <in.json> <out.json>
//   in.json: {"<id>": {"tex": "...", "display": true|false}, ...}
//   out.json: {"<id>": {"html": "<math>..."} or {"error": "..."}, ...}
import { readFile, writeFile } from 'node:fs/promises';
import { createRequire } from 'node:module';
import path from 'node:path';

const [modules, input, output] = process.argv.slice(2);
if (!output) {
  console.error('usage: node katex.mjs <node_modules directory> <in.json> <out.json>');
  process.exit(2);
}
const katex = createRequire(path.join(modules, 'noop.js'))('katex');
const formulas = JSON.parse(await readFile(input, 'utf8'));
const result = {};
for (const [id, { tex, display }] of Object.entries(formulas)) {
  try {
    result[id] = {
      html: katex.renderToString(tex, { displayMode: Boolean(display), output: 'mathml', throwOnError: true, strict: 'error' }),
    };
  } catch (error) {
    result[id] = { error: String(error.message || error) };
  }
}
await writeFile(output, JSON.stringify(result));
