"""Adapt mobile file.attach image references to Hermes's prompt.submit media contract."""
from dataclasses import replace
from functools import wraps
from pathlib import Path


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

    submission._factory_mobile_images = True
    AuthorityConnection.submission = submission
