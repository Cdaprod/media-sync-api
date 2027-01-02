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


def main():
    config = json.load(sys.stdin)
    with open(config['ca'], encoding='ascii') as ca:
        der = ssl.PEM_cert_to_DER_cert(ca.read())
    if hashlib.sha256(der).hexdigest() != config['ca_sha256']:
        raise ValueError('CA pin mismatch')
    context = ssl.create_default_context(cafile=config['ca'])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                         urllib.request.HTTPSHandler(context=context))
    def request(path, token=None, method='GET', headers=None):
        h = dict(headers or {})
        if token:
            h['Authorization'] = 'Bearer ' + token
        return opener.open(urllib.request.Request(config['origin']+path, headers=h, method=method), timeout=30)
    ready_deadline = time.monotonic()+60
    while True:
        try:
            with request('/api/blackbox/v1/capacity', config['object_token']) as response:
                if json.load(response)['store_id'] != config['store_id']:
                    raise ValueError('Canonical identity mismatch')
            break
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, ssl.SSLCertVerificationError) or time.monotonic() >= ready_deadline:
                raise
            time.sleep(2)
    try:
        request('/api/blackbox-files/v1/assets')
        raise ValueError('Unauthenticated request accepted')
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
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
    if (page['source_id'] != config['source_id'] or page['next_offset'] is not None
            or len(page['assets']) < config['expected_minimum']):
        raise ValueError('Filesystem identity or pagination mismatch')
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
        print(json.dumps({'qualification_failed':type(exc).__name__}), file=sys.stderr)
        sys.exit(1)
