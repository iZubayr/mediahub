"""Exercise the installed yt-dlp without credentials or an Instagram connection.

Run with the worker virtualenv: python tests/worker_offline.py [--bench].
Only Instagram initialization and the upstream response are synthetic.
"""
import argparse
import json
import os
from pathlib import Path
from statistics import median
import struct
import subprocess
import sys
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
OPTIONS = [
    '--ignore-config', '--no-plugin-dirs', '--no-cache-dir', '--no-progress',
    '--socket-timeout', '12', '--retries', '1', '--extractor-retries', '1',
    '--no-warnings', '--no-cookies', '--no-cookies-from-browser', '--use-extractors',
    'Instagram', '--ignore-no-formats-error', '--no-check-formats',
    '--dump-single-json', '--skip-download', '--',
]
FIXTURE = r"""
import os, sys
def offline(event, _):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError("Unexpected network access")
sys.addaudithook(offline)
import yt_dlp
from yt_dlp.extractor.instagram import InstagramIE
from yt_dlp.utils import ExtractorError
def fake_json(self, url, code, **kwargs):
    item = {'code': code, 'user': {'is_private': True}}
    if code.endswith('d' * 28):
        return {'data': ['unexpected']}
    if code.endswith('t' * 28):
        item['user'] = 'unexpected'
    if code.endswith('a' * 28):
        item['age_limit'] = 18
    if code.endswith('y' * 28):
        item['code'] = 'Unrelated'
    if code.endswith('b' * 28):
        item['is_besties_media'] = True
    return {'data': {'xig_polaris_media': {
        'code':code, 'if_not_gated_logged_out':item,
        'gating_ruling': {'blocked':True} if code.endswith('z' * 28) else None}}}
def initialize(self):
    self.test_ready = True
def extract(self, url):
    assert self.test_ready
    code = url.rstrip('/').split('/')[-1]
    if code == 'Private':
        raise ExtractorError('private', expected=True)
    if code.startswith('DbA_XYZ9876'):
        if not code.endswith('q' * 28):
            self._download_json('https://www.instagram.com/api/graphql',code)
        code = code[:11]
    return {'id': code, 'title': 'fixture', 'ext': 'mp4',
            'url': 'https://fixture.cdninstagram.com/video.mp4'}
InstagramIE._real_initialize = initialize
InstagramIE._download_json = fake_json
InstagramIE._real_extract = extract
"""
HELPER = (ROOT / 'src' / 'public_worker.py').read_text(encoding='utf-8')
BASE = 'https://www.instagram.com/reel/'


def frame(pipe):
    raw = pipe.read(9)
    assert len(raw) == 9, 'incomplete worker frame'
    kind, length, init = struct.unpack('>cII', raw)
    assert length <= 8 << 20
    data = pipe.read(length)
    assert len(data) == length
    return kind, data, init


# Run the pinned Instagram extractor itself. Only the HTTP transport is fake.
HTTP_FIXTURE = r"""
import io, json, os, sys, urllib.parse
import yt_dlp
from yt_dlp.extractor.instagram import _pk_to_id
from yt_dlp.networking.common import Response
from yt_dlp.networking.exceptions import HTTPError

def offline(event, _):
    if event in ('socket.connect', 'socket.getaddrinfo'):
        raise RuntimeError('Unexpected network access')
sys.addaudithook(offline)
def fake_http(self, request):
    url = request.url
    path = urllib.parse.urlsplit(url)
    def respond(data, status=200, headers=None):
        res = Response(io.BytesIO(data), url, headers or {}, status=status)
        if status != 200:
            raise HTTPError(res)
        return res
    if path.path == '/':
        print('HTTP init', file=sys.stderr)
        if os.environ.get('FIXTURE_LIMIT_INIT'):
            return respond(b'', 429, {'Retry-After': '45'})
        return respond(b'<script id="__eqmc">{"l":"fixture"}</script>')
    if path.path.endswith('/get_ruling_for_content/'):
        pk = urllib.parse.parse_qs(path.query)['target_id'][0]
        code = _pk_to_id(pk)
        print('HTTP ruling', code, file=sys.stderr)
        if code == 'StopAtLimit':
            return respond(b'', 429, {'Retry-After': '42'})
        if code == 'OnlyForSome':
            return respond(b'''{"status":"ok","title":"This content isn't available to everyone","description":"It can't be seen by certain audiences."}''')
        return respond(b'{"status":"ok"}')
    if path.path == '/api/graphql':
        pk = json.loads(urllib.parse.parse_qs(request.data.decode())['variables'][0])['media_id']
        code = _pk_to_id(pk)
        print('HTTP graphql', code, file=sys.stderr)
        if code == 'JsonLimited':
            return respond(b'{"status":"fail","message":"Please wait a few minutes before you try again."}')
        if code == 'TryOnceMore' and not getattr(self, 'retried', False):
            self.retried = True
            return respond(b'', 503)
        gated = code in ('OnlyForSome', 'GatedNoItem')
        item = {'code': code, 'pk': pk, 'title':'test','user':{'is_private': False},
                'video_versions':[{'url':'https://fixture.cdninstagram.com/video.mp4'}]}
        return respond(json.dumps({'data':{'xig_polaris_media':{
            'code':code,'gating_ruling':{'blocked':True} if gated else None,
            'if_not_gated_logged_out':None if gated else item,
        }}}).encode())
    print('HTTP unexpected', file=sys.stderr)
    return respond(b'')
yt_dlp.YoutubeDL.urlopen = fake_http
"""


def check_access_sequence(prefix, env):
    import io
    codes = ['OnlyForSome', 'PublicVideo', 'GatedNoItem', 'TryOnceMore', 'JsonLimited', 'StopAtLimit']
    result = subprocess.run(
        [*prefix, HTTP_FIXTURE + HELPER, *OPTIONS], capture_output=True, env=env, timeout=30,
        input=''.join(f'{BASE}{code}/\n' for code in codes).encode(),
    )
    trace = [s for s in result.stderr.decode('utf-8', 'replace').splitlines() if s.startswith('HTTP ')]
    assert result.returncode == 0, trace
    pipe = io.BytesIO(result.stdout)
    assert frame(pipe) == (b'R', b'', 0)
    replies = {code: frame(pipe)[:2] for code in codes}
    assert not pipe.read()
    assert 'HTTP graphql OnlyForSome' not in trace, trace
    assert trace[:4] == ['HTTP init', 'HTTP ruling OnlyForSome',
                        'HTTP ruling PublicVideo', 'HTTP graphql PublicVideo'], trace
    assert 'HTTP unexpected' not in trace, trace
    for code in ['OnlyForSome', 'GatedNoItem']:
        tag, body = replies[code]
        assert tag == b'E' and b"available to everyone" in body, (code, tag)
    for code in ['PublicVideo', 'TryOnceMore']:
        tag, body = replies[code]
        assert tag == b'V' and json.loads(body)['id'] == code, (code, tag, trace)
    assert trace.count('HTTP graphql TryOnceMore') == 2, trace
    for code in ['JsonLimited', 'StopAtLimit']:
        tag, body = replies[code]
        assert tag == b'L' and len(body) == 4 and int.from_bytes(body, 'big') > 0, (code, tag)
    assert int.from_bytes(replies['StopAtLimit'][1], 'big') == 42
    assert 'HTTP graphql StopAtLimit' not in trace, trace

    # A startup 429 used to be swallowed by warmup; do not initialize a
    # second session or look up the first user's URL during Retry-After.
    limited = subprocess.run(
        [*prefix, HTTP_FIXTURE + HELPER, *OPTIONS], capture_output=True, timeout=30,
        env={**env, 'FIXTURE_LIMIT_INIT':'1', 'MEDIAHUB_WARM_SESSION':'1'},
        input=f'{BASE}PublicVideo/\n'.encode(),
    )
    assert limited.returncode == 0
    assert limited.stderr.count(b'HTTP init') == 1 and b'HTTP ruling' not in limited.stderr
    pipe = io.BytesIO(limited.stdout)
    assert frame(pipe) == (b'R', b'', 0)
    tag, body, _ = frame(pipe)
    assert tag == b'L' and 40 <= int.from_bytes(body, 'big') <= 45 and not pipe.read()


def exercise(bench):
    keys = ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'WINDIR', 'PROGRAMDATA', 'TEMP', 'TMP')
    env = {k: os.environ[k] for k in keys if k in os.environ}
    prefix = [sys.executable, '-I', '-u', '-c']
    # The adapter uses private extractor APIs. A different installation
    # must exit before it sends a ready frame, even on a warm start.
    mismatch = subprocess.run(
        [*prefix, FIXTURE + "\nyt_dlp.version.__version__ = '0.0.0'\n" + HELPER, *OPTIONS],
        input=b'', capture_output=True, env={**env, 'MEDIAHUB_WARM_SESSION': '1'}, timeout=20,
    )
    assert mismatch.returncode == 2 and not mismatch.stdout, 'incompatible worker started'
    check_access_sequence(prefix, env)
    samples = []
    start = perf_counter()
    with subprocess.Popen(
        [*prefix, FIXTURE + HELPER, *OPTIONS],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        env={**env, 'MEDIAHUB_WARM_SESSION': '1'},
    ) as proc:
        try:
            assert frame(proc.stdout) == (b'R', b'', 0)
            startup = (perf_counter() - start) * 1000
            for index in range(76):
                code = 'Private' if index == 51 else f'Video{index}'
                start = perf_counter()
                proc.stdin.write(f'{BASE}{code}/\n'.encode())
                proc.stdin.flush()
                kind, data, _ = frame(proc.stdout)
                elapsed = (perf_counter() - start) * 1000
                if code == 'Private':
                    assert kind == b'E' and b'private' in data
                else:
                    assert kind == b'V' and json.loads(data)['id'] == code
                    samples.append(elapsed)
            # Only the complete link, explicitly returned by the logged-out
            # response, can be relayed once. Never carry approval across jobs.
            for suffix in ['x' * 28, 'q' * 28, '', 'y' * 28, 'z' * 28, 'b' * 28,
                           'a' * 28, 'd' * 28, 't' * 28, 'x' * 28]:
                proc.stdin.write(f'{BASE}DbA_XYZ9876{suffix}/\n'.encode())
                proc.stdin.flush()
                kind, data, _ = frame(proc.stdout)
                if suffix == 'x' * 28:
                    assert kind == b'V' and json.loads(data).get('mediahub_share') is True
                elif suffix == 'a' * 28:
                    assert kind == b'E' and b'age-restricted' in data
                else:
                    assert kind == b'E'
            proc.stdin.write(b'https://www.instagram.com/stories/fixture/\n')
            proc.stdin.flush()
            assert proc.wait(timeout=10) == 0 and not proc.stdout.read()
        finally:
            if proc.poll() is None:
                proc.kill()
    result = {'worker_start_ms': round(startup, 2), 'worker_samples': len(samples),
              'worker_p50_ms': round(median(samples), 2),
              'worker_p95_ms': round(sorted(samples)[71], 2)}
    if bench:
        cli = []
        for i in range(7):
            start = perf_counter()
            output = subprocess.check_output(
                [*prefix, FIXTURE + '\nyt_dlp.main()', *OPTIONS, f'{BASE}Video{i}/'],
                timeout=60, env=env,
            )
            cli.append((perf_counter() - start) * 1000)
            assert json.loads(output)['id'] == f'Video{i}'
        result.update(cli_samples=len(cli), cli_p50_ms=round(median(cli), 2))
    print(json.dumps(result))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--bench', action='store_true')
    exercise(parser.parse_args().bench)
