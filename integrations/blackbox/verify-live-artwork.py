"""Wait for the existing bounded thumbnail lane to resolve desktop artwork."""
import concurrent.futures
import json
import os
import time
import urllib.error
import urllib.request

from desktop_files import DesktopFiles


def main():
    page = DesktopFiles.configured(None).store.data('/assets?limit=100')
    rows = [x for x in page['assets'] if x['artwork_available']]
    overall_deadline = time.monotonic()+180
    def verify(row):
        req = urllib.request.Request('http://127.0.0.1:8795/api/media/library/thumbnail/'+row['asset_id']
            +'?revision='+row['revision'], headers={'Authorization':'Bearer '+os.environ['BRIDGE_TOKEN']})
        deadline = min(overall_deadline, time.monotonic()+20)
        while time.monotonic()<deadline:
            try:
                with urllib.request.urlopen(req, timeout=30) as response:
                    if response.status==200:
                        data = response.read(2*1024**2+1)
                        return len(data)<=2*1024**2 and data.startswith(bytes([255,216]))
                    if response.status!=202:
                        return False
            except urllib.error.HTTPError:
                return False
            except OSError:
                pass
            time.sleep(1)
        return False
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(verify, rows))
    print(json.dumps(dict(artwork_expected=len(rows), artwork_verified=sum(results),
        photo_acquisition_requested=False)))


if __name__ == '__main__':
    main()
