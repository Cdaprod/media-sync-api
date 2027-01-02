"""Read-only, authenticated Companion verification. Prints aggregate counts only."""
import json
import os
import sqlite3
import subprocess
import urllib.parse
import urllib.request

from render_plan import build_render_plan, digest


def main():
    db = sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    def get(path, headers=None):
        h = {'Authorization':'Bearer '+os.environ['BRIDGE_TOKEN'], **(headers or {})}
        return urllib.request.urlopen(urllib.request.Request('http://127.0.0.1:8795'+path, headers=h), timeout=30)
    rows = db.execute("SELECT id,filename,revision FROM media_assets WHERE source='desktop_filesystem'").fetchall()
    counts = dict(registered=len(rows), searchable=0, intelligence_metadata_ready=0, range_verified=0)
    for row in rows:
        with get('/api/assets?'+urllib.parse.urlencode({'query':row['filename']})) as response:
            found = json.load(response)
        assets = found if isinstance(found, list) else found.get('assets', [])
        counts['searchable'] += any(a['asset_id']==row['id'] for a in assets)
        meta = db.execute('SELECT 1 FROM retrieval_records WHERE id=? AND revision=?',
                          ('asset:'+row['id'], row['revision'])).fetchone()
        counts['intelligence_metadata_ready'] += bool(meta)
        with get('/api/assets/'+row['id']+'/stream?revision='+row['revision'], {'Range':'bytes=0-63'}) as response:
            counts['range_verified'] += response.status==206 and len(response.read(65))==64
    photo = db.execute("""SELECT a.id,a.revision,n.payload FROM media_assets a
        JOIN native_assets n ON n.asset_id=a.id JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        WHERE a.source='apple_photos' AND json_extract(n.payload,'$.revision')=a.revision
        AND json_extract(n.payload,'$.media_type')='video' AND json_extract(n.payload,'$.duration')>0 LIMIT 1""").fetchone()
    mixed = False
    decoded = 0
    if rows and photo:
        desktop = rows[0]
        original = db.execute("SELECT payload FROM media_representations WHERE asset_id=? AND kind='original'",
                              (desktop['id'],)).fetchone()
        duration = json.loads(original[0])['evidence']['duration_seconds']
        output = dict(container='mp4', width=1280, height=720, fit='contain', crop_confirmed=False)
        timeline, recipes, selections, sources = [], {}, {}, {}
        for i, (asset, revision, provider, seconds) in enumerate((
            (desktop['id'],desktop['revision'],'desktop_filesystem',duration),
            (photo['id'],photo['revision'],'apple_photos',json.loads(photo['payload'])['duration']))):
            length = min(1_000_000, int(seconds*1_000_000))
            source = dict(asset_id=asset, revision=revision)
            interval = dict(start=0, end=length, rate=1_000_000)
            selection, recipe = f'selection-{i}', f'recipe-{i}'
            component = dict(schema_version=1,source=source,interval=interval,selection_id=selection,output=output,operations=[])
            recipes[recipe] = dict(content=component,content_hash=digest(component))
            selections[selection] = dict(asset_id=asset,revision=revision,start=0,end=length/1e6)
            sources[asset] = dict(provider=provider,revision=revision,references=[
                dict(revision=revision,media_type='video',duration=seconds)])
            timeline.append(dict(source=source,selection_id=selection,recipe_revision=recipe,
                source_interval=interval,timeline_start=sum(t['duration'] for t in timeline),duration=length))
        content = dict(schema_version=1,rate=1_000_000,duration=sum(t['duration'] for t in timeline),
                       destination='personal',output=output,audio='preserve',timeline=timeline,captions=[])
        plan = build_render_plan(dict(composition_id='qualification',revision_id='qualification',
                                 content=content,content_hash=digest(content)),recipes,selections,sources)
        mixed = len(plan['plan']['segments'])==2 and not plan['render_authorized']
    if rows:
        from desktop_files import FilesStore, RemoteOriginal
        row = rows[0]
        size = db.execute('SELECT size FROM media_assets WHERE id=?',(row['id'],)).fetchone()[0]
        store = FilesStore(os.environ['BLACKBOX_FILES_ORIGIN'], os.environ['BLACKBOX_FILES_SOURCE_ID'],
            os.environ['BLACKBOX_FILES_READ_TOKEN'], os.environ['BLACKBOX_FILES_CA_FILE'],
            os.environ['BLACKBOX_FILES_CA_SHA256'], asset_id=row['id'])
        remote = RemoteOriginal(store, row['revision'], size, filename=row['filename'])
        with remote.encoder_gateway() as url:
            frame = subprocess.run(['ffmpeg','-nostdin','-v','error','-i',url,'-frames:v','1',
                '-f','image2pipe','-c:v','mjpeg','pipe:1'],capture_output=True,timeout=45,check=True).stdout
            decoded = int(frame.startswith(bytes([255,216])))
    print(json.dumps(dict(counts=counts, mixed_live_metadata_preflight=mixed,
                          decoded_frames=decoded, render_executed=False, physical_playback_verified=False)))


if __name__ == '__main__':
    main()
