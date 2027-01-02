"""Qualify a bounded saved metadata draft through the authenticated Companion API.

Requires --save-draft. Creates two virtual selections and one composition draft.
It never requests PhotoKit media, runs inference, renders or publishes.
"""
import json
import os
import sqlite3
import sys
import urllib.error
import urllib.request

stage = 'metadata'


def main():
    global stage
    if sys.argv[1:] not in (['--save-draft'], ['--diagnose']):
        raise ValueError('Explicit draft confirmation required')
    db = sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro', uri=True)
    desktop = db.execute("""SELECT a.id,a.revision FROM media_assets a
        JOIN media_representations r ON r.asset_id=a.id AND r.kind='original'
        WHERE a.source='desktop_filesystem' AND json_extract(r.payload,'$.revision')=a.revision
        AND json_extract(r.payload,'$.evidence.duration_seconds')>=1 ORDER BY a.id LIMIT 1""").fetchone()
    photo = db.execute("""SELECT a.id,a.revision FROM media_assets a
        JOIN native_assets n ON n.asset_id=a.id JOIN media_agents g ON g.id=n.agent_id AND g.revoked=0
        WHERE a.source='apple_photos' AND json_extract(n.payload,'$.revision')=a.revision
        AND json_extract(n.payload,'$.media_type')='video' AND json_extract(n.payload,'$.duration')>=1
        ORDER BY a.id LIMIT 1""").fetchone()
    if not desktop or not photo:
        raise ValueError('Current source metadata unavailable')
    if sys.argv[1:] == ['--diagnose']:
        from assets import Runtime
        from desktop_files import DesktopFiles
        class ReadOnlyInventory:
            def connect(self):
                return sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro', uri=True)
        runtime = Runtime.__new__(Runtime)
        runtime.inventory = ReadOnlyInventory()
        runtime.desktop_files = DesktopFiles.configured(runtime)
        duration = runtime.source_duration(*desktop)
        print(json.dumps(dict(desktop_duration_valid=duration>=1)))
        return

    def call(path, body=None):
        headers = {'Authorization':'Bearer '+os.environ['BRIDGE_TOKEN']}
        if body is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request('http://127.0.0.1:8795'+path, headers=headers,
            data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req, timeout=40) as response:
            return json.load(response)

    clips = []
    for source, name in ((desktop, 'desktop'), (photo, 'photos')):
        stage = name+'-selection'
        result = call('/api/media/clips', dict(asset_id=source[0], revision=source[1],
            start=0, end=1, name='MEDIA-FILES-01 qualification '+name))
        clips.append(result['clip_id'])
    stage = 'composition'
    draft = call('/api/media/compositions', dict(name='MEDIA-FILES-01 mixed qualification',
        selection_ids=clips, output=dict(container='mp4',width=1280,height=720,fit='contain')))
    stage = 'render-plan'
    plan = call('/api/media/compositions/'+draft['revision_id']+'/render-plan')
    stage = 'playback-manifest'
    manifest = call('/api/media/compositions/'+draft['revision_id']+'/playback-manifest')
    if len(plan['plan']['segments']) != 2 or len(manifest['manifest']['segments']) != 2:
        raise ValueError('Mixed draft verification failed')
    print(json.dumps(dict(saved_mixed_draft=True, segments=2, plan_state=plan['state'],
        playback_manifest_state=manifest['state'], render_executed=False,
        photo_acquisition_requested=False)))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        print(json.dumps(dict(error=type(exc).__name__, status=getattr(exc,'code',None), stage=stage)), file=sys.stderr)
        sys.exit(1)
