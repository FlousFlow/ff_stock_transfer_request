"""Reject incomplete Arabic localization against Odoo's actual exported catalog."""
import sys
import polib

template = polib.pofile(sys.argv[1])
catalog = polib.pofile(sys.argv[2])
translated = {e.msgid: e for e in catalog if e.translated()}
missing = [e for e in template if e.msgid not in translated]
reference_errors = 0
print(f"Canonical Odoo translation terms: {len(template)}; translated: {len(template)-len(missing)}; missing: {len(missing)}")
for entry in missing:
    print("MISSING:", repr(entry.msgid), entry.occurrences)
for entry in template:
    if entry.msgid in translated:
        actual = {path for path, line in translated[entry.msgid].occurrences}
        expected = {path for path, line in entry.occurrences if not path.startswith("code:")}
        absent = expected - actual
        if absent:
            reference_errors += 1
            print("MISSING REFERENCE:", repr(entry.msgid), sorted(absent))
print(f"Terms with missing model/view references: {reference_errors}")
if missing or reference_errors:
    sys.exit(1)
