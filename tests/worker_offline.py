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
