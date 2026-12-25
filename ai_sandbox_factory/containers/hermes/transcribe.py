#!/opt/hermes/.venv/bin/python -I
"""Convert browser dictation for a local Qwen3-ASR server that needs WAV."""
import io
import json
from pathlib import Path
import re
import sys
import wave

import av
import httpx


def wav_bytes(source):
    formats = {'.webm': 'matroska', '.ogg': 'ogg', '.wav': 'wav', '.mp4': 'mov', '.m4a': 'mov',
               '.aac': 'aac', '.mp3': 'mp3', '.flac': 'flac'}
    fmt = formats.get(source.suffix.lower())
    if not fmt:
        raise ValueError('Unsupported dictation format.')
    # Some clients label AAC in an M4A container as audio/aac. Hermes
    # uses .webm for unknown MIME types. Keep decoding limited to audio.
    if fmt in ('aac', 'matroska'):
        with source.open('rb') as raw:
            if raw.read(8)[4:] == b'ftyp':
                fmt = 'mov'
    buffer = io.BytesIO()
    with source.open('rb') as raw, av.open(raw, format=fmt) as audio, wave.open(buffer, 'wb') as out:
        out.setparams((1, 2, 16000, 0, 'NONE', ''))
        resample = av.AudioResampler(format='s16', layout='mono', rate=16000)

        def write(frame):
            for chunk in resample.resample(frame):
                if out.getnframes() + chunk.samples > 16000 * 60 * 15:
                    raise ValueError('Dictation exceeds 15 minutes.')
                out.writeframesraw(bytes(chunk.planes[0])[:2 * chunk.samples])

        for frame in audio.decode(audio=0):
            write(frame)
        write(None)
        if not out.getnframes():
            raise ValueError('Empty dictation.')
    return buffer.getvalue()


def main(source, destination):
    cfg = json.loads(Path('/opt/pi-security/config/hermes.json').read_text())['speech']['openai']
    if not re.fullmatch(r'http://127[.]0[.]0[.]1:19431/r/local-[0-9]+/v1', cfg['base_url']):
        raise SystemExit('Local transcription is unavailable.')
    fields = {'model': cfg['model']}
    if cfg.get('language'):
        fields['language'] = cfg['language']
    with httpx.Client(timeout=120, trust_env=False) as client:
        response = client.post(cfg['base_url'] + '/audio/transcriptions', data=fields,
                               files={'file': ('dictation.wav', wav_bytes(Path(source)), 'audio/wav')})
        response.raise_for_status()
        Path(destination).write_text(response.json()['text'], encoding='utf-8')


if __name__ == '__main__':
    main(*sys.argv[1:])
