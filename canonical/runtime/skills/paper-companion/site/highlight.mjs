// SPDX-License-Identifier: Apache-2.0
// Highlight Lean code for a paper-companion site with Shiki (https://shiki.style, MIT licence).
// Usage: node highlight.mjs <node_modules directory> <in.json> <out.json>
//   in.json: {"<id>": "<Lean code>", ...}; out.json: {"<id>": "<html>", ...}
import { readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { pathToFileURL } from 'node:url';

const [modules, input, output] = process.argv.slice(2);
if (!output) {
  console.error('usage: node highlight.mjs <node_modules directory> <in.json> <out.json>');
  process.exit(2);
}
const entry = pathToFileURL(path.join(modules, 'shiki', 'dist', 'index.mjs')).href;
const { createHighlighter } = await import(entry);
const highlighter = await createHighlighter({ themes: ['github-light'], langs: ['lean4'] });
const snippets = JSON.parse(await readFile(input, 'utf8'));
const result = {};
for (const [id, code] of Object.entries(snippets)) {
  result[id] = highlighter.codeToHtml(code, { lang: 'lean4', theme: 'github-light' });
}
await writeFile(output, JSON.stringify(result));
