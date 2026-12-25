"""Recover a failed Hermes Mobile voice note on the configured local ASR route."""
import asyncio
import logging
from functools import wraps
import os
from pathlib import Path
import re
import stat
import tempfile

_FAILED = re.compile(
    r'Listen to this voice message and respond to it\.\n'
    r'MEDIA:(/[^\n]+/(voice-message-[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}\.m4a))\n'
    r'@file:\1\n\n\[voice message could not be transcribed automatically; the audio is attached above\]',
    re.IGNORECASE | re.ASCII,
)


def recover(note, home, transcribe):
    """Read only one bounded upload. Never feed ASR output back into reference expansion."""
    root = home / 'attachments'
    path = root / note[2]
    if str(path) != note[1] or root.resolve() != root:
        raise ValueError('Not a profile attachment')
    directory = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(note[2], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 25 * 1024 * 1024:
            raise ValueError('Invalid voice upload')
        audio = stream.read(info.st_size)
    if audio[4:8] != b'ftyp':
        raise ValueError('Expected M4A')
    with tempfile.TemporaryDirectory() as temp:
        clip = Path(temp) / 'note.m4a'
        clip.write_bytes(audio)
        result = transcribe(str(clip))
    transcript = (result.get('transcript') or '').strip()
    if not result.get('success') or not transcript:
        raise ValueError('No transcript')
    return f'MEDIA:{path}\n\nTranscript:\n{transcript}'


def install():
    from gateway import session_context_refs as refs
    from gateway.session_surface import surface_turn_client
    from hermes_constants import get_hermes_home

    original = refs.authored_reference_context
    if getattr(original, '_factory_voice', False):
        return

    @wraps(original)
    async def expand(runner, event, source, session_key, message_text):
        # Run after admission (including duplicate detection), before Hermes tells
        # the model to open a binary file. Leave successful transcripts alone.
        if (source.platform == refs.Platform.LOCAL and message_text == event.text
                and (note := _FAILED.fullmatch(message_text))
                and (surface_turn_client() or {}).get('kind') == 'mobile'):
            from speech.transcription.transcriber import _load_stt_config, transcribe_audio
            stt = _load_stt_config()
            if stt.get('enabled') and stt.get('provider') == 'factoryasr':
                def local(path):
                    return transcribe_audio(path, source='gateway', route=('factoryasr', stt))

                try:
                    return await asyncio.to_thread(recover, note, get_hermes_home(), local), ''
                except Exception as error:
                    logging.getLogger(__name__).warning('Mobile note transcription failed (%s)', type(error).__name__)
                    event._gateway_turn_refusal = (
                        'Could not transcribe the saved voice note. Check local voice input and try again.')
                    return None
        return await original(runner, event, source, session_key, message_text)

    expand._factory_voice = True
    refs.authored_reference_context = expand
