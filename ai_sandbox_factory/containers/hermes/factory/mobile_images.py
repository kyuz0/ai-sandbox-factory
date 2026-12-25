"""Adapt mobile file.attach image references to Hermes's prompt.submit media contract."""
from dataclasses import replace
from functools import wraps
from pathlib import Path
import re


def promote(payload, home, references, stage):
    """Only rewrite explicit file chips from the active profile's upload directory."""
    root = home / 'attachments'
    if root.resolve() != root:
        return payload
    text = payload['text']
    parts, images, start = [], [], 0
    for ref in references:
        if ref.kind != 'file' or ref.line_start is not None:
            continue
        path = Path(ref.target)
        if path.parent != root or path.suffix.lower() not in ('.jpg', '.jpeg', '.png', '.webp', '.gif'):
            continue
        try:
            if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
                continue
            image = stage(path)
        except OSError:
            continue  # Let Hermes report the original file reference.
        if image:
            images.append(image)
            parts.append(text[start:ref.start])
            start = ref.end
    if not images:
        return payload
    return {**payload, 'text': ''.join([*parts, text[start:]]).strip(), 'attachments': images}


def display(row, root, format_ref):
    """Render a retained camera upload without changing stored/model history."""
    content = row.get('content')
    if row.get('role') != 'user' or not isinstance(content, str) or '[screenshot]' not in content:
        return row
    ask = (row.get('display_metadata') or {}).get('typed_ask')
    if isinstance(ask, str) and content.startswith(ask + '\n[screenshot]'):
        # Hermes stamps the text before adding internal notes to a media turn.
        content = ask + re.match(r'(?:\n\[screenshot\])+', content[len(ask):])[0]
        row = {**row, 'content': content}
    refs = []
    markers = re.search(r'(?:\n\[screenshot\])+\Z', content)
    if not markers:
        return row
    text = content[:markers.start()]
    for _ in range(markers[0].count('\n')):
        text, _, hint = text.rpartition('\n')
        match = re.fullmatch(r'\[Image attached at: (.+)\]', hint)
        if not match:
            return row
        path = Path(match[1])
        if (path.parent.parent != root or path.name in ('', '.', '..')
                or not re.fullmatch('[a-f0-9]{64}', path.parent.name)):
            return row
        refs.append('@image:' + format_ref(str(path)))
    caption = text.removesuffix('\n')
    return {**row, 'content': '\n'.join(filter(None, [caption, *reversed(refs)]))}


def _display_row(row):
    if not row or row.get('role') != 'user' or '[screenshot]' not in (row.get('content') or ''):
        return row
    from agent.context_references import format_reference_value
    from gateway.session_ingress_media import native_inputs_root
    return display(row, native_inputs_root(), format_reference_value)


def install():
    # The mobile app uses file.attach + @file even for camera JPEGs. The
    # gateway's text expander only creates a binary-file note for those.
    from gateway.session_controls import AuthorityConnection
    original = AuthorityConnection.submission
    if getattr(original, '_factory_mobile_images', False):
        return

    @wraps(original)
    def submission(connection, ref, params, **kwargs):
        request = original(connection, ref, params, **kwargs)
        payload = request.payload
        text = payload.get('text')
        if ((payload.get('client') or {}).get('kind') != 'mobile' or 'attachments' in payload
                or not isinstance(text, str) or '@file:' not in text):
            return request
        connection.authority.authorize(connection.actor, ref, 'session:submit')
        from agent.context_references import parse_context_references
        from agent.image_routing import decide_image_input_mode
        from gateway.session_ingress_media import _open_regular, sniff_image_mime, _ATTACHMENT_LIMIT
        from hermes_cli.config import load_config
        from hermes_constants import get_hermes_dir
        from tui_gateway.prompt_attachments import stage_image_bytes, _ATTACH_BYTES_MAX_BYTES

        cfg = load_config()
        model = cfg.get('model') or {}
        if decide_image_input_mode(model.get('provider'), model.get('default'), cfg) != 'native':
            return request
        refs = parse_context_references(text, plugins=False)
        if len(refs) > _ATTACHMENT_LIMIT:
            return request
        home = Path(connection.authority.profile_id)
        cache = get_hermes_dir('cache/images', 'image_cache', home=home)

        def stage(path):
            with _open_regular(path) as stream:
                data = stream.read(_ATTACH_BYTES_MAX_BYTES + 1)
            mime = sniff_image_mime(data)
            if mime and len(data) <= _ATTACH_BYTES_MAX_BYTES:
                staged = stage_image_bytes(cache, data, path.suffix.lower(), prefix='upload')
                return {'path': str(staged), 'mime': mime}

        return replace(request, payload=promote(payload, home, refs, stage))

    # REST history and session.resume(display_projection=True) share the
    # upstream display helper. Mobile also renders the raw resume rows.
    from agent import compaction_display
    project = compaction_display.project_compaction_message_for_display

    @wraps(project)
    def project_display(message):
        return _display_row(project(message))

    original_resume = AuthorityConnection.resume

    @wraps(original_resume)
    async def resume(connection, ref, params):
        result = await original_resume(connection, ref, params)
        if (connection.client or {}).get('kind') == 'mobile' and result.get('messages'):
            return {**result, 'messages': [_display_row(row) for row in result['messages']]}
        return result

    compaction_display.project_compaction_message_for_display = project_display
    AuthorityConnection.resume = resume
    submission._factory_mobile_images = True
    AuthorityConnection.submission = submission
