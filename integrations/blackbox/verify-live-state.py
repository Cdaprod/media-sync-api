"""Read-only catalog and local inference-service readiness observations."""
import json
import os
import sqlite3
import urllib.request

db = sqlite3.connect('file:/var/lib/blackbox/inventory.sqlite3?mode=ro', uri=True)
registered = db.execute("SELECT count(*) FROM media_assets WHERE source='desktop_filesystem'").fetchone()[0]
metadata = db.execute("""SELECT count(*) FROM media_assets a JOIN retrieval_records r
    ON r.id='asset:'||a.id AND r.revision=a.revision WHERE a.source='desktop_filesystem'""").fetchone()[0]
model = os.getenv('OLLAMA_MODEL','qwen3-vl:2b-instruct')
installed = False
reachable = False
try:
    if 'cloud' not in model.lower():
        url = os.getenv('OLLAMA_URL','http://ollama:11434').rstrip('/')+'/api/tags'
        with urllib.request.urlopen(url,timeout=5) as response:
            tags = json.load(response)
        reachable = True
        installed = any(m.get('name')==model and m.get('digest') for m in tags.get('models',[]))
except (OSError, ValueError):
    pass
print(json.dumps(dict(registered=registered, intelligence_metadata_ready=metadata,
    local_model_service_reachable=reachable, configured_local_model_installed=bool(installed),
    inference_executed=False)))
