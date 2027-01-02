"""Apply the narrowly scoped de57199 virtual-clip compatibility fix."""
import pathlib
import sys

path = pathlib.Path(sys.argv[1])
source = path.read_text(encoding='utf-8')
old = """        with self.r.db() as db:row=db.execute('SELECT payload FROM native_assets WHERE asset_id=? LIMIT 1',(b.asset_id,)).fetchone()
        if a['revision']!=b.revision or not row or b.end<=b.start or b.end>json.loads(row[0])['duration']:raise ValueError('Invalid virtual clip interval or revision')"""
new = """        duration=self.r.source_duration(b.asset_id,b.revision)
        if a['revision']!=b.revision or b.end<=b.start or b.end>duration:raise ValueError('Invalid virtual clip interval or revision')"""
if source.count(old) != 1:
    raise SystemExit('Unexpected virtual-clip implementation')
path.write_text(source.replace(old, new), encoding='utf-8')
