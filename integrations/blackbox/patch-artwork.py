"""Fix desktop artwork lookup for the source-agnostic thumbnail reference."""
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
source = path.read_text(encoding='utf-8')
old = "def artwork(self, asset):\n        key, revision = asset['locator'], asset['revision']"
new = "def artwork(self, asset):\n        key, revision = asset['asset_id'], asset['revision']"
if source.count(old) != 1:
    raise SystemExit('Unexpected artwork implementation')
path.write_text(source.replace(old, new), encoding='utf-8')
