// Behavioural smoke for web: load the shared package the way app.js does and call it.
// Usage (via scripts/smoke/web-smoke.sh): node --preserve-symlinks scripts/smoke/web-smoke.mjs <web-dir> <browser|node>
// The package is a symlink into KMP_template_shared; --preserve-symlinks makes its dependencies
// (@js-joda/core, ...) resolve from the web project's node_modules (like preserveSymlinks in vite.config.js).
//
// Every function the package's .d.ts declares without arguments is called and printed; it must not throw (or reject)
// and must not return an empty string. A few functions have checks of their own on top of that.
//
//   browser: a minimal navigator is stubbed, as in a page; getDeviceModel() must be "Browser".
//   node:    plain Node, no stub; getDeviceModel() must be "Node".
//
// (Before shared commit 1085402 the node variant failed: JsPlatformHelper read navigator.userAgent unconditionally.)
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [webDir, mode] = process.argv.slice(2);
if (!webDir || !['browser', 'node'].includes(mode)) { console.error('usage: web-smoke.mjs <web-dir> <browser|node>'); process.exit(2); }

const firstLine = (e) => String(e && e.stack ? e.name + ': ' + e.message : e).split('\n')[0];
const report = (msg) => console.error(`SMOKE FAIL (web/${mode}): behaviour is broken, not the build: ${msg}`);
const fail = (msg) => { report(msg); process.exit(1); };

// Always: Node 21+ has a navigator of its own (userAgent "Node.js/<major>"), which would make shared see Node.
if (mode === 'browser') {
  Object.defineProperty(globalThis, 'navigator', { value: { userAgent: 'web-smoke' }, configurable: true });
}

let shared, declarations;
try {
  const entry = createRequire(join(webDir, 'package.json')).resolve('KMP_template_shared-shared');
  shared = await import(pathToFileURL(entry).href);
  const { types } = JSON.parse(readFileSync(join(dirname(entry), 'package.json'), 'utf8'));
  declarations = readFileSync(join(dirname(entry), types), 'utf8');
} catch (e) {
  fail(`cannot load KMP_template_shared-shared: ${firstLine(e)}`);
}

// The .d.ts tells functions apart from classes, which are functions too at run time.
const names = [...declarations.matchAll(/^export declare function (\w+)(?:<[^(]*>)?\(\)/gm)].map((m) => m[1]);

// What a function must return beyond "not empty"; these functions must also exist.
const nonEmpty = (v) => typeof v === 'string' && v !== '';
const model = mode === 'browser' ? 'Browser' : 'Node';
const specific = {
  getInfo: [(v) => typeof v === 'string' && v.includes('Hello from KMP module'), 'the greeting'],
  getDeviceModel: [(v) => v === model, `"${model}"`],
  getOsVersion: [nonEmpty, 'a non-empty string'],
};

let failures = 0;
const broken = (msg) => { report(msg); failures += 1; };

for (const name of Object.keys(specific)) {
  if (!names.includes(name)) broken(`${name}() is not exported by the package`);
}
for (const name of names) {
  let value;
  try {
    if (typeof shared[name] !== 'function') throw new Error('declared in the .d.ts but not exported');
    value = await shared[name]();
  } catch (e) {
    broken(`${name}() threw: ${firstLine(e)}`);
    continue;
  }
  console.log(`${name}() = ${value}`);
  const [accepts, expected] = specific[name] ?? [];
  if (value === null || value === undefined) broken(`${name}() returned ${value}`);
  else if (value === '') broken(`${name}() returned an empty string`);
  else if (accepts && !accepts(value)) broken(`${name}() returned ${JSON.stringify(value)}, expected ${expected}`);
}
if (failures) process.exit(1);
console.log(`SMOKE OK (web/${mode})`);
