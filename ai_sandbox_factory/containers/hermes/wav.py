#!/usr/bin/python3 -I
"""Hermes command provider for local speech servers without MP3 output."""
import http.client
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit


def main(source, destination):
    speech = json.loads(Path('/opt/pi-security/config/hermes.json').read_text())['synthesis']
    url = urlsplit(speech['base_url'])
    if not speech['local'] or url.hostname != '127.0.0.1' or url.port != 19431:
        raise SystemExit('Local voice output is unavailable.')
    request = json.dumps({'model': speech['model'], 'voice': speech['voice'],
                          'input': Path(source).read_text(encoding='utf-8'), 'response_format': 'wav'})
    client = http.client.HTTPConnection(url.hostname, url.port, timeout=60)
    try:
        client.request('POST', url.path + '/audio/speech', request, {'Content-Type': 'application/json'})
        response = client.getresponse()
        if response.status != 200:
            raise SystemExit(f'Speech request failed (HTTP {response.status}). Check the voice and model.')
        data = response.read(32_000_001)
        if len(data) > 32_000_000 or data[:4] != b'RIFF' or data[8:12] != b'WAVE':
            raise SystemExit('The local speech server did not return a valid WAV.')
        Path(destination).write_bytes(data)
    finally:
        client.close()


if __name__ == '__main__':
    main(*sys.argv[1:])
