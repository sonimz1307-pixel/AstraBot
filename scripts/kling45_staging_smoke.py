"""Exercise ONLY the synthetic Kling 4.5 staging HTTP service; never invoke KIE."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--expected-revision')
    parser.add_argument('--output')
    args = parser.parse_args()
    base = args.base_url.rstrip('/')
    parsed = urlsplit(base)
    host = parsed.hostname or ''
    render = base == 'https://nabex-backend-stage.onrender.com'
    token = os.environ.get('KLING45_STAGING_ACCESS_TOKEN')
    if render and not token:
        raise ValueError('The existing Render backend requires the dedicated acceptance token')
    if not (render or (parsed.scheme == 'https' and host.startswith('nabex-kling45-staging') and host.endswith('.onrender.com'))
            or (parsed.scheme == 'http' and host in {'localhost', '127.0.0.1'})):
        raise ValueError('Only the dedicated Kling 4.5 synthetic staging host is allowed')

    def request(path, data=None, *, json_result=True):
        body = json.dumps(data).encode() if data is not None else None
        headers = {'Content-Type': 'application/json'}
        if render:
            headers['Authorization'] = f'Bearer {token}'
        req = Request(base + path, data=body, headers=headers)
        with urlopen(req, timeout=50) as response:
            raw = response.read()
            return json.loads(raw) if json_result else raw

    health = request('/health')
    assert health['synthetic_only'] is True and health['paid_generation_enabled'] is False
    assert health['provider_transport'] == 'httpx.MockTransport'
    if render:
        assert health['database'] == 'nabex-trends-staging'
        assert health['redis'] == 'nabex-redis-stage' and health['worker_ready'] is True
        denied = Request(base + '/api/workspace/video/run',
                         data=b'{"provider":"kling45","user_id":1001}',
                         headers={'Content-Type': 'application/json', 'Authorization': 'Bearer unauthorized'})
        try:
            with urlopen(denied, timeout=15):
                raise AssertionError('An untrusted account reached the staging generation endpoint')
        except HTTPError as error:
            assert error.code == 401
    if args.expected_revision:
        assert health['revision'] == args.expected_revision, health['revision']
    results = []
    for scenario in ['success', 'image_success', 'pause_once', 'failed', 'accepted_lost_reply']:
        resolution, expected_cost = ('480p', 5) if scenario in {'image_success', 'failed'} else ('1080p', 20)
        fields = {'provider': 'kling45', 'mode': 'text_to_video', 'prompt': 'Synthetic staging acceptance scene',
                  'duration': 5, 'resolution': resolution, 'max_tokens': expected_cost,
                  'client_request_id': 'acceptance-' + uuid4().hex}
        if scenario == 'image_success':
            fields.update(mode='image_to_video', prompt='', first_frame_url='https://fixtures.example.invalid/first.png',
                          last_frame_url='https://fixtures.example.invalid/last.png')
        accepted = request('/api/workspace/video/run', fields)
        assert accepted['cost_tokens'] == expected_cost, accepted
        ident = accepted['generation_id']
        report = request('/staging/report/' + ident)
        if render:
            assert report['generation']['user_id'] == os.environ['KLING45_PILOT_TELEGRAM_ID']
        job = report['jobs'][0]['id']
        first = request('/staging/process/' + job, {'scenario': 'success' if scenario == 'image_success' else scenario})
        second = request('/staging/process/' + job, {'scenario': 'success'})
        replay = request('/api/workspace/video/run', fields)
        assert replay['idempotent_replay'] and replay['generation_id'] == ident
        report = request('/staging/report/' + ident)
        assert report['provider_creates'] == 1, report
        expected = 'failed' if scenario == 'failed' else 'needs_reconciliation' if scenario == 'accepted_lost_reply' else 'completed'
        assert second['status'] == expected, second
        assert report['ledger'] == [{'amount': expected_cost, 'refunded': int(scenario == 'failed')}], report
        if scenario == 'pause_once':
            assert first['status'] == 'pending' and report['jobs'][0]['task']
        if scenario == 'accepted_lost_reply':
            assert first['status'] == 'pending' and report['jobs'][0]['task'] is None
        results.append({'scenario': scenario, 'status': expected, 'resolution': resolution,
                        'cost_tokens': expected_cost, 'provider_creates': 1, 'debit_rows': 1,
                        'refund_rows': int(scenario == 'failed'), 'request_replay_deduplicated': True})
    fields['client_request_id'] = 'invalid-' + uuid4().hex
    fields['duration'] = 46
    try:
        request('/api/workspace/video/run', fields)
        raise AssertionError('Invalid duration was accepted')
    except HTTPError as error:
        assert error.code == 400
    result = request('/staging/result.mp4', json_result=False)
    fixture = Path(__file__).resolve().parents[1] / 'tests/fixtures/kling45-staging-result.mp4'
    assert b'ftyp' in result[:32] and hashlib.sha256(result).digest() == hashlib.sha256(fixture.read_bytes()).digest()
    evidence = {'base_url': base, 'revision': health['revision'], 'synthetic_only': True,
                'paid_generation_enabled': False, 'scenarios': results, 'invalid_duration_rejected': True,
                'fixture_download_verified': True, 'fixture_bytes': len(result)}
    if args.output:
        Path(args.output).write_text(json.dumps(evidence, indent=2) + '\n')
    print(json.dumps(evidence, indent=2))


if __name__ == '__main__':
    main()
