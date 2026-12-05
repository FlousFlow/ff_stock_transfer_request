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
