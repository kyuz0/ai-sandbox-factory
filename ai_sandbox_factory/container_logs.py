"""Native container-log command shared by terminal and browser clients."""

from . import sandbox


def command(config, container, *, tail=None, follow=False):
    if sandbox.inspect(config, container) is None:
        raise ValueError(f'Container {container!r} does not exist for {config["name"]}. Run list --json to inspect its containers.')
    args = [config['engine'], 'logs']
    if tail is not None:
        args += ['--tail', str(tail)]
    if follow:
        args += ['--follow']
    return [*args, container]
