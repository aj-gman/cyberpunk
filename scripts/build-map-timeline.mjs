#!/usr/bin/env node
/**
 * build-map-timeline.mjs — assemble one dated map-viewer snapshot from an
 * Azgaar FMG .map save plus the SVG layers produced by fmg_extract_map.py.
 *
 * Usage:
 *   node scripts/build-map-timeline.mjs \
 *     --save path/to/save.map \
 *     --layers path/to/extracted-svgs \
 *     --date 2021-12 \
 *     --label "December 2021" \
 *     [--extra influence=path/to/war-svgs:states] \
 *     [--skip religions] \
 *     [--conflict-glow 9:10] \
 *     [--vector-political]
 *
 * Reads:  the layer SVGs in --layers (whichever exist) plus its tables.json,
 *         both produced by scripts/fmg_extract_map.py.
 * Writes: src/site/img/map-viewer/data/<date>/   (layer SVGs + meta.json)
 *         src/site/img/map-viewer/data/manifest.json  (entry added/replaced)
 *
 * --extra <preset>=<dir>:<layer> takes one layer from a different save and
 * points that preset at it, e.g. December 2021 onwards draws influence from
 * the war map's states instead of the legacy religions layer. The extra
 * save's table for that layer becomes the legend source.
 *
 * --conflict-glow <a>:<b> writes conflict.svg: the border the two states
 * with those ids share, drawn as a pulsing red glow. Both fills come from
 * the same cell mesh, so their shared edges are identical polylines and
 * matching endpoints is enough to find them.
 *
 * --vector-political marks the date's political view as vector: borders,
 * zones and labels from this save instead of the baked political tiles.
 *
 * Notes:
 *   - --date is the in-world timeline key (YYYY-MM). It is never guessed
 *     from the file's filesystem date; ask the user for it.
 *   - Layer SVGs must be in FMG canvas coordinates (viewBox 0 0 1920 1080);
 *     the viewer stretches them onto the 15360x8640 tile grid (exactly 8x).
 *   - Names can repeat across ids; paths are keyed on id + fill color.
 */
import { readFileSync, writeFileSync, mkdirSync, existsSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const args = {};
const extras = [];
const skips = [];
for (let i = 2; i < process.argv.length; i++) {
  const key = process.argv[i].replace(/^--/, '');
  if (key === 'vector-political') { args[key] = true; continue; }
  const value = process.argv[i + 1];
  if (key === 'extra') { extras.push(value); i++; continue; }
  if (key === 'skip') { skips.push(value); i++; continue; }
  if (key === 'conflict-glow') { args[key] = value; i++; continue; }
  args[key] = value;
  i++;
}
const { save, layers, date, label } = args;
if (!save || !layers || !date || !label) {
  console.error('Required: --save <file.map> --layers <dir> --date <YYYY-MM> --label "<label>"');
  process.exit(1);
}
if (!/^[a-z0-9][a-z0-9-]*$/.test(date)) {
  console.error(`--date "${date}" must be a lowercase slug (e.g. 2021-12)`);
  process.exit(1);
}

const repoRoot = join(dirname(fileURLToPath(import.meta.url)), '..');
const viewerDir = args.out || join(repoRoot, 'src/site/img/map-viewer');
const dataDir = join(viewerDir, 'data');
const dateDir = join(dataDir, date);
const hatchDefsPath = join(dirname(fileURLToPath(import.meta.url)), 'fmg_hatching_defs.svg');

// FMG draw order; the viewer stacks them the same way.
// provinces.svg is extracted but never drawn by the viewer: province
// borders come from borders.svg, names from labels.svg.
const KNOWN_LAYERS = ['basemap', 'cultures', 'religions', 'states',
  'zones', 'borders', 'routes', 'burgicons', 'labels'];
// Tables the viewer reads: legend sources plus the zone names the
// political districts are built from.
const LEGEND_TABLES = ['cultures', 'religions', 'states', 'zones'];
const HATCH_FILL = /^url\(#(hatch\d+)(?:-([0-9a-f]{6})(?:-([0-9a-f]{6}))?)?(?:-r([1-9]\d?|1[0-7]\d|180))?(?:-s(2[5-9]|[3-9]\d|[1-9]\d\d|1000))?\)$/;

// ── 1. Tables from the extracted save (cultures / religions / states) ───
function readTables(dir) {
  const path = join(dir, 'tables.json');
  if (!existsSync(path)) {
    console.error(`No tables.json in ${dir} - run scripts/fmg_extract_map.py first.`);
    process.exit(1);
  }
  return JSON.parse(readFileSync(path, 'utf8'));
}

const mainTables = readTables(layers);

// ── 2. Hatch swatches for the legend ───────────────────────────────────
// A hatch fill ("url(#hatch2-d52d0a-s192)") cannot be a CSS color. Rebuild
// the recolored tile from the base pattern and hand the viewer a data URI.
let hatchBases = null;
function hatchSwatch(fill) {
  const match = typeof fill === 'string' ? fill.match(HATCH_FILL) : null;
  if (!match) return null;
  const [, baseId, ink, background, angle, size] = match;
  if (!hatchBases) {
    hatchBases = new Map();
    if (existsSync(hatchDefsPath)) {
      const text = readFileSync(hatchDefsPath, 'utf8');
      for (const m of text.matchAll(/<pattern id="(hatch\d+)"[^>]*>[\s\S]*?<\/pattern>/g)) {
        hatchBases.set(m[1], m[0]);
      }
    }
  }
  const base = hatchBases.get(baseId);
  if (!base) return null;
  const color = ink ? `#${ink}` : '#000000';
  const transforms = [
    angle && `rotate(${angle})`,
    (base.match(/patternTransform="([^"]*)"/) || [])[1],
    size && size !== '100' && `scale(${size / 100})`
  ].filter(Boolean).join(' ');
  const openTag = base.match(/<pattern([^>]*)>/);
  if (!openTag) return null;
  const attrs = openTag[1]
    .replace(/\s*patternTransform="[^"]*"/, '')
    .replace(/\s*id="hatch\d+"/, '');
  const body = base
    .slice(openTag.index + openTag[0].length)
    .replace(/<\/pattern>[\s\S]*$/, '')
    .replace(/black/g, color);
  const bg = background ? `<rect width="100%" height="100%" fill="#${background}"/>` : '';
  const tile = `<pattern id="${baseId}"${attrs}${transforms ? ` patternTransform="${transforms}"` : ''}>${body}</pattern>`;
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"><defs>${tile}</defs>${bg}<rect width="100%" height="100%" fill="url(#${baseId})"/></svg>`;
  return `url("data:image/svg+xml,${encodeURIComponent(svg)}")`;
}

function legendEntries(table) {
  return table.map((entry) => {
    const swatch = hatchSwatch(entry.color);
    if (!swatch) return entry;
    const ink = /-([0-9a-f]{6})/.exec(entry.color);
    return { ...entry, color: ink ? `#${ink[1]}` : '#000000', swatch };
  });
}

// ── 3. Copy + normalize layer SVGs ──────────────────────────────────────
mkdirSync(dateDir, { recursive: true });
const available = [];
const presets = {};
for (const layer of KNOWN_LAYERS) {
  if (skips.includes(layer)) continue; // extracted but never drawn for this date
  const src = join(layers, `${layer}.svg`);
  if (!existsSync(src)) continue;
  let svg = readFileSync(src, 'utf8');
  const vb = svg.match(/viewBox="0 0 (\d+) (\d+)"/);
  if (!vb) { console.error(`${layer}.svg: no viewBox - skipped`); continue; }
  if (vb[1] !== '1920' || vb[2] !== '1080') {
    console.error(`WARNING: ${layer}.svg viewBox is ${vb[1]}x${vb[2]}, expected 1920x1080`);
  }
  // Exact stretch onto the 8x tile grid; interactive hover handled by the
  // viewer. Defs, styles, masks, hatches and fonts stay untouched - the
  // extracted layers rely on them for faithful rendering.
  if (!svg.includes('preserveAspectRatio')) {
    svg = svg.replace('<svg ', '<svg preserveAspectRatio="none" ');
  }
  writeFileSync(join(dateDir, `${layer}.svg`), svg);
  available.push(layer);
  console.log(`${layer}: ${(svg.match(/<path/g) || []).length} paths -> data/${date}/${layer}.svg`);
}

// Extra layers from another save (e.g. influence from the war map's states).
const extraTables = {};
for (const extra of extras) {
  const [preset, rest] = extra.split('=');
  const cut = (rest || '').lastIndexOf(':');
  const dir = rest.slice(0, cut);
  const layer = rest.slice(cut + 1);
  const src = join(dir, `${layer}.svg`);
  if (!existsSync(src)) {
    console.error(`--extra ${extra}: no ${layer}.svg in ${dir}`);
    process.exit(1);
  }
  let svg = readFileSync(src, 'utf8');
  if (!svg.includes('preserveAspectRatio')) svg = svg.replace('<svg ', '<svg preserveAspectRatio="none" ');
  writeFileSync(join(dateDir, `${layer}.svg`), svg);
  if (!available.includes(layer)) available.push(layer);
  const tables = readTables(dir);
  if (tables[layer]) extraTables[layer] = tables[layer];
  presets[preset] = { layer, table: layer };
  console.log(`${preset}: ${layer}.svg from ${dir} (${(svg.match(/<path/g) || []).length} paths)`);
}
if (args['vector-political']) {
  presets.political = { mode: 'vector' };
  console.log('political: vector mode (borders, zones, labels)');
}

if (available.length === 0) {
  console.error('No layer SVGs found in --layers dir. Run fmg_extract_map.py first.');
  process.exit(1);
}

// ── 3b. conflict glow (shared border between two states) ───────────────
function polylines(d) {
  const out = [];
  for (const sub of d.match(/M[^M]*/g) || []) {
    const nums = sub.match(/-?\d+(?:\.\d+)?(?:e-?\d+)?/g) || [];
    const points = [];
    for (let i = 0; i + 1 < nums.length; i += 2) points.push([Number(nums[i]), Number(nums[i + 1])]);
    if (points.length > 1) out.push(points);
  }
  return out;
}

function buildConflictGlow(file, idA, idB) {
  const svg = readFileSync(file, 'utf8');
  const paths = {};
  for (const tag of svg.match(/<path\b[^>]*>/g) || []) {
    const id = (tag.match(/\bid="state(\d+)"/) || [])[1];
    const d = (tag.match(/\bd="([^"]*)"/) || [])[1];
    if (id && d) paths[id] = d;
  }
  if (!paths[idA] || !paths[idB]) {
    console.error(`conflict glow: state${idA} or state${idB} not found in ${file}`);
    return null;
  }
  const key = ([x, y]) => `${x.toFixed(3)},${y.toFixed(3)}`;
  const a = polylines(paths[idA]);
  const b = new Set();
  for (const line of polylines(paths[idB])) for (const point of line) b.add(key(point));
  const shared = [];
  for (const line of a) {
    for (let i = 0; i < line.length; i++) {
      const p = line[i];
      const q = line[(i + 1) % line.length];
      if (b.has(key(p)) && b.has(key(q))) shared.push([p, q]);
    }
  }
  if (!shared.length) {
    console.error(`conflict glow: state${idA} and state${idB} share no border`);
    return null;
  }
  const d = shared
    .map(([p, q]) => `M${p[0].toFixed(1)},${p[1].toFixed(1)}L${q[0].toFixed(1)},${q[1].toFixed(1)}`)
    .join('');
  const length = shared.reduce((sum, [p, q]) => sum + Math.hypot(q[0] - p[0], q[1] - p[1]), 0);
  const out = `<?xml version='1.0' encoding='utf-8'?>
<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080" viewBox="0 0 1920 1080" version="1.1"><defs><style>
@keyframes conflictPulse { 0%, 100% { opacity: 0.4; } 50% { opacity: 1; } }
#conflict { animation: conflictPulse 2.4s ease-in-out infinite; }
</style></defs><g id="conflict" fill="none" stroke-linecap="round" stroke-linejoin="round">
<path id="conflict-halo" d="${d}" stroke="#ff1a1a" stroke-width="18" opacity="0.25"/>
<path id="conflict-glow" d="${d}" stroke="#ff2b2b" stroke-width="9" opacity="0.6"/>
<path id="conflict-core" d="${d}" stroke="#ff6060" stroke-width="3"/>
</g></svg>
`;
  writeFileSync(join(dateDir, 'conflict.svg'), out);
  console.log(`conflict glow: state${idA}/state${idB} share ${shared.length} edges (${Math.round(length)} px of border) -> data/${date}/conflict.svg`);
  return 'conflict';
}

if (args['conflict-glow']) {
  const [idA, idB] = String(args['conflict-glow']).split(':');
  const layer = buildConflictGlow(join(dateDir, 'states.svg'), idA, idB);
  if (layer && !available.includes(layer)) available.push(layer);
}

// ── 4. meta.json (tables incl. extinct entries, for legends) ────────────
const tables = {};
for (const key of LEGEND_TABLES) {
  const table = extraTables[key] || mainTables[key];
  if (!table || !table.length) continue;
  const rows = table.filter((entry) => typeof entry === 'object');
  if (key === 'zones') {
    // Zones carry their cell lists; the viewer only needs id and name.
    tables[key] = rows.map(({ i, name }) => ({ i, name }));
    continue;
  }
  tables[key] = legendEntries(rows).map(({ i, name, color, swatch, removed }) =>
    swatch ? { i, name, color, swatch } : removed ? { i, name, color, removed } : { i, name, color });
}
writeFileSync(join(dateDir, 'meta.json'), JSON.stringify({ label, tables }, null, 2) + '\n');

// ── 5. manifest.json ────────────────────────────────────────────────────
const manifestPath = join(dataDir, 'manifest.json');
let manifest = { dates: [] };
if (existsSync(manifestPath)) manifest = JSON.parse(readFileSync(manifestPath, 'utf8'));
manifest.dates = manifest.dates.filter((d) => d.id !== date);
const entry = { id: date, label, layers: available };
if (Object.keys(presets).length) entry.presets = presets;
manifest.dates.push(entry);
manifest.dates.sort((a, b) => a.id.localeCompare(b.id));
writeFileSync(manifestPath, JSON.stringify(manifest, null, 2) + '\n');
console.log(`manifest: ${manifest.dates.length} date(s): ${manifest.dates.map((d) => d.id).join(', ')}`);
