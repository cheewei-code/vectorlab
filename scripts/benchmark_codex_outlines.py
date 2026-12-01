"""Run the real Codex outline pipeline on Benchmark 01 and save review artifacts.

Run from the repository root:
  .venv/bin/python scripts/benchmark_codex_outlines.py --output /tmp/vectorlab-codex
The browser harness reuses the application's scoring functions verbatim.
"""
import argparse
import base64
from io import BytesIO
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import outlines
from providers import label_parts, load_connections, uses_outlines
from scene import render_scene
from webapp import open_image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--connection', help='Codex connection ID; defaults to the first Codex connection')
    args = parser.parse_args()
    connections = load_connections(ROOT / 'connections.json')
    identifier = args.connection or next(key for key, value in connections.items() if value['type'] == 'codex')
    config = connections[identifier]
    if config['type'] != 'codex' or not uses_outlines(config):
        parser.error('Choose a Codex connection with outlines enabled')
    args.output.mkdir(parents=True, exist_ok=True)
    image = open_image((ROOT / 'benchmarks/benchmark-01.png').read_bytes())
    normalized = BytesIO()
    image.save(normalized, 'PNG')
    started = time.perf_counter()
    measured = outlines.measure(image)
    traced = time.perf_counter()
    marked = BytesIO()
    outlines.mark_image(image, measured).save(marked, 'PNG')
    plan, model = label_parts(config, normalized.getvalue(), marked.getvalue(), *image.size,
                              outlines.label_listing(measured))
    labelled = time.perf_counter()
    scene, notes = outlines.assemble(measured, plan, plan.get('title'))
    svg = render_scene(scene)
    report = {'connection': identifier, 'model': model, 'trace_seconds': traced - started,
              'label_seconds': labelled - traced, 'total_seconds': time.perf_counter() - started,
              'svg_bytes': len(svg.encode()), 'notes': notes,
              'reference': {'edges': 1.0, 'fine': 1.0, 'pixels': .984, 'shape': .999}}
    for name, value in [('scene', scene), ('plan', plan), ('timing', report)]:
        (args.output / f'{name}.json').write_text(json.dumps(value, indent=2) + '\n')
    (args.output / 'output.svg').write_text(svg)
    app = (ROOT / 'web/app.js').read_text()
    # Include the exact scoring and SVG rasterization helpers from the app.
    scoring = app[app.index('function sourcePixels('):app.index('function ensureScore(')]
    raster = app[app.index('async function rasterize('):app.index('// Pixel-compare two versions')]
    constants = '\n'.join(line for line in app.splitlines() if line.startswith('const ') and
                          any(line.startswith('const ' + name + ' ') for name in
                              ['SCORE_SIDE', 'MATCH_RADIUS', 'FINE_SIDE', 'FINE_RADIUS', 'EDGE_STEP', 'REVIEW_REGIONS']))
    html = '''<!doctype html><meta charset="utf-8"><title>Codex outline benchmark</title>
<style>img{width:48%;vertical-align:top}pre{white-space:pre-wrap}</style>
<img id="original"><img id="render"><pre id="result">Running</pre><script>'''
    html += constants + '\n' + '''
const original = document.getElementById('original');
let imageSize, sourceSample;
const imageToken = 1;
function svgUrl(svg) { return URL.createObjectURL(new Blob([svg], {type:'image/svg+xml'})); }
''' + scoring + raster
    html += '\nconst svg = ' + json.dumps(svg) + ';\n'
    html += "original.src = 'data:image/png;base64," + base64.b64encode(normalized.getvalue()).decode() + "';\n"
    html += '''document.getElementById('render').src = svgUrl(svg);
(async () => { await original.decode(); imageSize = {width:original.naturalWidth,height:original.naturalHeight};
const score = await measure(svg); document.getElementById('result').textContent = JSON.stringify(score);
document.title = 'Benchmark complete'; })().catch(e => document.getElementById('result').textContent = e.stack);
</script>'''
    (args.output / 'compare.html').write_text(html)
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
