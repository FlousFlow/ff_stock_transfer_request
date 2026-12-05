"""Static checks only; not an Odoo runtime test."""
from pathlib import Path
import ast
import csv
import xml.etree.ElementTree as ET

root = Path(__file__).resolve().parents[1] / 'ff_stock_transfer_request'
for path in root.rglob('*.py'):
    ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
for path in root.rglob('*.xml'):
    ET.parse(path)
for path in root.rglob('*.csv'):
    with path.open(encoding='utf-8', newline='') as f:
        rows = list(csv.reader(f))
    assert all(len(row) == len(rows[0]) for row in rows), path
manifest = ast.literal_eval((root / '__manifest__.py').read_text())
for filename in manifest['data']:
    assert (root / filename).is_file(), filename
print('Static Python, XML, CSV and manifest checks passed')

# Release metadata and storefront rules that can be validated locally.
import re
assert 0 < len(manifest['name']) <= 25, 'Store name length'
assert re.fullmatch(r'20\.0\.\d+\.\d+\.\d+', manifest['version']), 'Version format'
assert manifest['license'] == 'LGPL-3', 'Expected existing project license'
assert manifest['depends'] and all(isinstance(dep, str) for dep in manifest['depends'])
for filename in manifest['images']:
    assert (root / filename).is_file(), filename
icon = root / 'static/description/icon.png'
assert icon.read_bytes().startswith(b'\x89PNG\r\n\x1a\n'), 'Invalid PNG icon'
page = (root / 'static/description/index.html').read_text(encoding='utf-8')
assert not re.search(r'[\u0600-\u06ff]|&#(?:15[7-9]\d|16\d\d);', page), 'Store description must be English'
assert not re.search(r'<script\b|<iframe\b|\bon\w+\s*=', page, re.I), 'Forbidden active content'
for img in re.findall(r'<img\b[^>]*\bsrc="([^"]+)"', page, re.I):
    assert '://' not in img and (root / 'static/description' / img).is_file(), img
print('Store metadata, PNG icon, cover and English HTML checks passed')
