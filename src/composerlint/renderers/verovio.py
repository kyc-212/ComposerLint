"""Optional pinned renderer, isolated from the M1 process and source files."""
from importlib.metadata import version, PackageNotFoundError
import json
from pathlib import Path
import subprocess
import sys
from composerlint.viewer_source import fail
from composerlint.renderers.xml_tie_order import reorder_deferred_ties


def render(xml, start=None, end=None, width=1800, *, notation_page=None):
    try:
        if version('verovio') != '6.3.0':
            fail('renderer_unavailable', 'Viewer requires the approved optional Verovio 6.3.0.')
    except PackageNotFoundError:
        fail('renderer_unavailable', 'Optional Verovio 6.3.0 is not installed; use text selection.')
    prepared_xml = reorder_deferred_ties(xml)
    try:
        cp = subprocess.run([sys.executable, '-I', '-B', str(Path(__file__).with_name('verovio_worker.py'))],
            input=json.dumps(dict(xml=prepared_xml, start=start, end=end, width=width, notation_page=notation_page)),
            capture_output=True, text=True, timeout=15, start_new_session=True)
    except subprocess.TimeoutExpired:
        fail('render_timeout', 'Notation rendering exceeded 15 seconds; worker terminated.')
    if cp.returncode or len(cp.stdout.encode()) > 64 * 1024 * 1024:
        fail('render_failed', 'Renderer failed or exceeded its output budget. ' + cp.stderr.strip()[:2048])
    try:
        result = json.loads(cp.stdout)
    except ValueError:
        fail('render_failed', 'Renderer returned an invalid response.')
    if result.get('package_version') != '6.3.0':
        fail('renderer_unavailable', 'Renderer process did not use official Verovio 6.3.0.')
    if not result.get('pages') or any(len(svg.encode()) > 8 * 1024 * 1024 for svg in result['pages']):
        fail('asset_too_large', 'A complete SVG page exceeded 8 MiB; use M1 text evidence.')
    # Import errors/warnings are significant: never hide an engraving loss.
    if cp.stderr.strip() or result['log'].strip():
        warning = (cp.stderr.strip() or result['log'].strip())[:2048]
        fail('render_failed', 'Renderer reported a notation warning: ' + warning)
    return result
