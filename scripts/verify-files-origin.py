import hashlib
import json
import ssl
import sys
import time
import urllib.error
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


stage = 'configuration'


def main():
    global stage
    config = json.load(sys.stdin)
    with open(config['ca'], encoding='ascii') as ca:
        der = ssl.PEM_cert_to_DER_cert(ca.read())
    if hashlib.sha256(der).hexdigest() != config['ca_sha256']:
        raise ValueError('CA pin mismatch')
    context = ssl.create_default_context(cafile=config['ca'])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=context))
    def request(path, token=None, method='GET', headers=None, origin=None):
        h = dict(headers or {})
        if token:
            h['Authorization'] = 'Bearer ' + token
        req = urllib.request.Request((origin or config['origin'])+path, headers=h, method=method)
        for attempt in range(3):
            try:
                return opener.open(req, timeout=30)
            except urllib.error.HTTPError:
                raise
            except urllib.error.URLError as exc:
                if isinstance(exc.reason, ssl.SSLCertVerificationError) or attempt == 2:
                    raise
                time.sleep(1 + attempt)
    stage = 'canonical-health'
    ready_deadline = time.monotonic()+60
    while True:
        try:
            with request('/api/blackbox/v1/capacity', config['object_token'], origin=config.get('canonical_origin')) as response:
                if json.load(response)['store_id'] != config['store_id']:
                    raise ValueError('Canonical identity mismatch')
            break
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError) or time.monotonic() >= ready_deadline:
                raise
            time.sleep(2)
    stage = 'unauthenticated-denial'
    try:
        request('/api/blackbox-files/v1/assets')
        raise ValueError('Unauthenticated request accepted')
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
    stage = 'inventory-readiness'
    deadline = time.monotonic()+420
    while True:
        try:
            with request('/api/blackbox-files/v1/assets?limit=100', config['files_token']) as response:
                page = json.load(response)
            if len(page['assets']) >= config['expected_minimum'] or time.monotonic() >= deadline:
                break
            time.sleep(35)
        except urllib.error.HTTPError as exc:
            if exc.code != 503 or time.monotonic() >= deadline:
                raise
            time.sleep(5)
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError) or time.monotonic() >= deadline:
                raise
            time.sleep(2)
    if (page['source_id'] != config['source_id'] or page['next_offset'] is not None
            or len(page['assets']) < config['expected_minimum']):
        raise ValueError('Filesystem identity or pagination mismatch')
    stage = 'range-qualification'
    count = 0
    for item in page['assets']:
        path = '/api/blackbox-files/v1/assets/'+item['asset_id']+'/content?revision='+item['revision']
        with request(path, config['files_token'], 'HEAD') as response:
            if response.headers['Content-Length'] != str(item['size_bytes']):
                raise ValueError('Length mismatch')
        with request(path, config['files_token'], headers={'Range':'bytes=0-63', 'If-Range':'"'+item['revision']+'"'}) as response:
            if (response.status != 206 or response.headers['Content-Range'] != f"bytes 0-63/{item['size_bytes']}"
                    or response.headers['X-BlackBox-Files-Source-ID'] != config['source_id']
                    or len(response.read(65)) != 64):
                raise ValueError('Range mismatch')
        count += 1
    print(json.dumps({'canonical_healthy':True, 'source_authenticated':True, 'ranges_verified':count}))


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:
        reason = getattr(exc, 'reason', None)
        print(json.dumps({'qualification_failed':type(exc).__name__, 'stage':stage,
                          'reason':type(reason).__name__ if reason else None}), file=sys.stderr)
        sys.exit(1)
