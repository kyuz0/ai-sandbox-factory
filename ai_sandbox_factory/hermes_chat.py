"""Foreground, host-only chat companion. Only scoped text crosses the ACP pipe."""
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import http.client
import json
import os
import re
import sqlite3
import ssl
from urllib.parse import urlsplit

from . import folders, sandbox
from .cli_support import prompt_secret


@dataclass(frozen=True)
class Message:
    event: str
    sender: str
    room: str
    thread: str
    text: str


def telegram(update):
    row = update.get('message') or {}
    user, chat = row.get('from', {}), row.get('chat', {})
    if (user.get('is_bot') is not False or chat.get('type') != 'private' or
            'forward_origin' in row or row.get('via_bot') or 'text' not in row):
        return
    return Message(str(update['update_id']), str(user['id']), str(chat['id']), '', row['text'])


class ACP:
    def __init__(self, engine, container_id, cwd):
        self.command = [engine, 'exec', '-i', '--workdir', cwd, container_id, 'hermes', 'acp']
        self.cwd = cwd
        self.sequence = 0
        self.sessions = {}

    async def __aenter__(self):
        self.child = await asyncio.create_subprocess_exec(
            *self.command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=2**20)
        try:
            await self.call('initialize', protocolVersion=1, clientCapabilities={})
            return self
        except BaseException:
            await self.close()
            raise

    async def __aexit__(self, *args):
        await self.close()

    async def close(self):
        self.child.stdin.close()
        try:
            await asyncio.wait_for(self.child.wait(), 30)
        except TimeoutError:
            self.child.kill()
            await self.child.wait()

    async def call(self, method, **params):
        self.sequence += 1
        request = dict(jsonrpc='2.0', id=self.sequence, method=method, params=params)
        self.child.stdin.write((json.dumps(request) + '\n').encode())
        await self.child.stdin.drain()
        chunks = []
        async with asyncio.timeout(600):
            while line := await self.child.stdout.readline():
                row = json.loads(line)
                if row.get('method') == 'session/update' and 'id' not in row:
                    data = row['params']
                    update = data['update']
                    if (method == 'session/prompt' and data['sessionId'] == params['sessionId']
                            and update['sessionUpdate'] == 'agent_message_chunk'):
                        content = update['content']
                        if content['type'] == 'text':
                            chunks.append(content['text'])
                    continue
                if 'method' in row:
                    if 'id' not in row:
                        continue
                    raise ValueError('ACP client requests are unavailable through chat.')
                if row.get('id') != self.sequence or 'result' not in row:
                    raise ValueError('Hermes did not complete the requested chat operation.')
                return row['result'], ''.join(chunks).strip()
        raise ValueError('The Hermes session ended. Reconnect after restarting the sandbox.')

    async def reply(self, message):
        key = (message.sender, message.room, message.thread)
        if key not in self.sessions:
            session, _ = await self.call('session/new', cwd=self.cwd, mcpServers=[])
            self.sessions[key] = session['sessionId']
        result, text = await self.call('session/prompt', sessionId=self.sessions[key],
                                       prompt=[{'type': 'text', 'text': message.text}])
        if result.get('stopReason') != 'end_turn' or not text:
            raise ValueError('Hermes did not finish a reply. Check the conversation before retrying.')
        return text


class Bridge:
    def __init__(self, agent, database, account, sender, room):
        self.agent, self.db = agent, database
        self.account, self.sender, self.room = account, sender, room
        database.execute('CREATE TABLE IF NOT EXISTS delivery '
                         '(account TEXT, event TEXT, status TEXT, PRIMARY KEY(account, event))')

    async def deliver(self, message, send):
        if (not message or message.sender != self.sender or message.room != self.room
                or not message.text.strip() or message.text.lstrip().startswith('/') or len(message.text) > 12000):
            return
        key = self.account, message.event
        with self.db:
            if not self.db.execute('INSERT OR IGNORE INTO delivery VALUES (?, ?, ?)', (*key, 'pending')).rowcount:
                return
        text = await self.agent.reply(message)
        await send(message, text)
        with self.db:
            self.db.execute("UPDATE delivery SET status='sent' WHERE account=? AND event=?", key)


def https(host, path, payload=None, authorization=None):
    # Do not follow redirects or send bot credentials through workspace transports.
    connection = http.client.HTTPSConnection(host, timeout=45, context=ssl.create_default_context())
    try:
        headers = {'Content-Type': 'application/json'}
        if authorization:
            headers['Authorization'] = authorization
        connection.request('GET' if payload is None else 'POST', path,
                           None if payload is None else json.dumps(payload).encode(), headers)
        response = connection.getresponse()
        if response.status in (401, 403):
            raise ValueError('Check the chat token and bot permissions.')
        if response.status == 409:
            raise ValueError('Another listener owns this bot. Disconnect that listener first.')
        if response.status == 429:
            raise ValueError('The chat service rate limit was reached. Reconnect later.')
        if not 200 <= response.status < 300:
            raise ValueError(f'Chat service returned HTTP {response.status}.')
        return json.loads(response.read(4 * 1024 * 1024))
    finally:
        connection.close()


@contextmanager
def listener(root, account):
    # One listener per bot across Factory state roots on this host.
    from .host_platform import private_runtime_dir
    digest = hashlib.sha256(account.encode()).hexdigest()
    with (private_runtime_dir() / ('hermes-' + digest)).open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('This bot is already connected.') from None
        database = sqlite3.connect(root / 'hermes-delivery.sqlite')
        try:
            yield database
        finally:
            database.close()


async def telegram_listen(root, agent, sender, token):
    if not re.fullmatch(r'[0-9]+:[a-zA-Z0-9_-]+', token) or not re.fullmatch(r'[1-9][0-9]*', sender):
        raise ValueError('Enter the Telegram bot token and your numeric Telegram user ID.')

    async def api(method, **fields):
        response = await asyncio.to_thread(https, 'api.telegram.org', '/bot' + token + '/' + method, fields)
        if not response.get('ok'):
            raise ValueError('Telegram could not complete this request.')
        return response['result']

    async def send(message, text):
        if len(text) > 4096:
            raise ValueError('Reply is too long for Telegram. Open the saved conversation in Hermes.')
        await api('sendMessage', chat_id=message.room, text=text, link_preview_options={'is_disabled': True})

    identity = await api('getMe')
    if (await api('getWebhookInfo'))['url']:
        raise ValueError('This bot uses a webhook. Choose a dedicated bot.')
    account = 'telegram:' + str(identity['id'])
    with listener(root, account) as db:
        bridge = Bridge(agent, db, account, sender, sender)
        print('Connected to @' + identity['username'] + ' for private messages from ' + sender + '. Ctrl+C disconnects.', flush=True)
        offset = 0
        while agent.child.returncode is None:
            for update in await api('getUpdates', offset=offset, timeout=25, allowed_updates=['message']):
                await bridge.deliver(telegram(update), send)
                offset = update['update_id'] + 1



def slack(payload, team, bot):
    row = payload.get('event', {})
    if (payload.get('team_id') != team or payload.get('is_ext_shared_channel')
            or row.get('type') != 'app_mention' or row.get('bot_id') or row.get('subtype')
            or row.get('user') == bot or row.get('files')):
        return
    prefix = f'<@{bot}>'
    text = row.get('text', '').strip()
    if text.startswith(prefix):
        return Message(payload['event_id'], row['user'], row['channel'],
                       row.get('thread_ts') or row['ts'], text[len(prefix):].strip())


def discord(data, guild, bot):
    user = data.get('author', {})
    if (data.get('guild_id') != guild or data.get('type') not in (0, 19) or
            user.get('bot') or data.get('webhook_id') or data.get('attachments')):
        return
    for mention in (f'<@{bot}>', f'<@!{bot}>'):
        text = data.get('content', '').strip()
        if text.startswith(mention):
            return Message(data['id'], user['id'], data['channel_id'], data['id'], text[len(mention):].strip())


def socket_url(url, service):
    parsed = urlsplit(url)
    host = parsed.hostname or ''
    valid = host == 'gateway.discord.gg' if service == 'discord' else (
        host.startswith('wss-') and host.endswith('.slack.com'))
    if not valid or parsed.scheme != 'wss' or parsed.username is not None or parsed.port not in (None, 443):
        raise ValueError('The service supplied an unexpected socket address.')
    return url


async def slack_socket(bridge, token, app_token, team, bot, connect):
    async def api(method, fields, key):
        result = await asyncio.to_thread(https, 'slack.com', '/api/' + method, fields, 'Bearer ' + key)
        if not result.get('ok'):
            raise ValueError('Check the Slack app, permissions and tokens.')
        return result

    async def send(message, text):
        if len(text) > 4000:
            raise ValueError('Open Hermes to read the long reply.')
        await api('chat.postMessage', dict(channel=message.room, thread_ts=message.thread,
                  text=text, mrkdwn=False, parse='none', unfurl_links=False, unfurl_media=False), token)

    identity = await api('auth.test', {}, token)
    if identity['team_id'] != team or identity['user_id'] != bot:
        raise ValueError('Slack account changed. Check the workspace and bot.')
    response = await api('apps.connections.open', {}, app_token)
    async with connect(socket_url(response['url'], 'slack'), proxy=None) as ws:
        if json.loads(await asyncio.wait_for(ws.recv(), 30))['type'] != 'hello':
            raise ValueError('Slack did not confirm the connection.')
        print('Connected to Slack. Mention the bot in the selected channel. Ctrl+C disconnects.', flush=True)
        async for raw in ws:
            envelope = json.loads(raw)
            if envelope.get('type') == 'disconnect':
                return
            if 'envelope_id' in envelope:
                await ws.send(json.dumps({'envelope_id': envelope['envelope_id']}))
            if envelope.get('type') == 'events_api':
                await bridge.deliver(slack(envelope['payload'], team, bot), send)


async def discord_socket(bridge, token, guild, bot, connect):
    async def api(path, fields=None):
        return await asyncio.to_thread(https, 'discord.com', '/api/v10/' + path, fields, 'Bot ' + token)

    async def send(message, text):
        if len(text) > 2000:
            raise ValueError('Open Hermes to read the long reply.')
        await api(f'channels/{message.room}/messages', dict(content=text, allowed_mentions={'parse': [],
            'replied_user': False}, message_reference={'message_id': message.event, 'fail_if_not_exists': True}))

    channel = await api('channels/' + bridge.room)
    if channel['guild_id'] != guild:
        raise ValueError('Choose a channel in the selected server.')
    gateway = socket_url((await api('gateway/bot'))['url'], 'discord')
    async with connect(gateway.rstrip('/') + '/?v=10&encoding=json', proxy=None) as ws:
        hello = json.loads(await asyncio.wait_for(ws.recv(), 30))
        if hello['op'] != 10:
            raise ValueError('Discord did not send a heartbeat interval.')
        interval = hello['d']['heartbeat_interval'] / 1000
        seq = None
        ready = False

        async def heartbeat():
            while True:
                await asyncio.sleep(interval)
                await ws.send(json.dumps({'op': 1, 'd': seq}))

        await ws.send(json.dumps({'op': 2, 'd': {'token': token, 'intents': 1 << 9,
                     'properties': {'os': os.name, 'browser': 'Factory', 'device': 'Factory'}}}))
        pulse = asyncio.create_task(heartbeat())
        try:
            async for raw in ws:
                event = json.loads(raw)
                if event.get('s') is not None:
                    seq = event['s']
                if event['op'] in (7, 9):
                    return
                if event['op'] == 1:
                    await ws.send(json.dumps({'op': 1, 'd': seq}))
                if event.get('t') == 'READY':
                    if event['d']['user']['id'] != bot:
                        raise ValueError('Discord bot changed. Check the token.')
                    ready = True
                    print('Connected to Discord. Mention the bot in the selected channel. Ctrl+C disconnects.', flush=True)
                if ready and event.get('t') == 'MESSAGE_CREATE':
                    await bridge.deliver(discord(event['d'], guild, bot), send)
        finally:
            pulse.cancel()
            await asyncio.gather(pulse, return_exceptions=True)


async def sockets(root, agent, service, sender, room, team, token, app_token):
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosed
    if service == 'slack':
        identity = await asyncio.to_thread(https, 'slack.com', '/api/auth.test', {}, 'Bearer ' + token)
        if not identity.get('ok') or identity['team_id'] != team:
            raise ValueError('Check the Slack token and workspace ID.')
        bot = identity['user_id']
    else:
        identity = await asyncio.to_thread(https, 'discord.com', '/api/v10/users/@me', None, 'Bot ' + token)
        if not identity.get('bot'):
            raise ValueError('Use a Discord bot token.')
        bot = identity['id']
    account = service + ':' + bot
    with listener(root, account) as db:
        bridge = Bridge(agent, db, account, sender, room)
        while agent.child.returncode is None:
            try:
                if service == 'slack':
                    await slack_socket(bridge, token, app_token, team, bot, connect)
                else:
                    await discord_socket(bridge, token, team, bot, connect)
            except ConnectionClosed as error:
                if error.rcvd and error.rcvd.code in (4004, 4010, 4011, 4012, 4013, 4014):
                    raise ValueError('Check bot credentials and permissions before reconnecting.') from None
            print('Connection closed. Reconnecting…', flush=True)
            await asyncio.sleep(5)


async def serve(root, config, service, sender, room, team, token, app_token):
    data = sandbox.inspect(config, sandbox.names(config)[0])
    if not data or not data['State']['Running']:
        raise ValueError('Start the Hermes sandbox before connecting.')
    async with ACP(config['engine'], data['Id'], folders.container_cwd(config)) as agent:
        if service == 'telegram':
            await telegram_listen(root, agent, sender, token)
        else:
            await sockets(root, agent, service, sender, room, team, token, app_token)


def run(args):
    from .cli_management import service
    manager = service(args)
    config = manager.config(args.name)
    if config.get('primary_agent') != 'hermes':
        raise ValueError('Select a Hermes sandbox.')
    platform = args.platform or input('Connect Telegram, Slack or Discord: ').strip().lower()
    if platform not in ('telegram', 'slack', 'discord'):
        raise ValueError('Choose telegram, slack or discord.')
    print('Use a dedicated bot. The selected person can run workspace tools as Hermes.')
    print('Keep this window open to receive messages. Ctrl+C disconnects and forgets the tokens.')
    sender = args.sender or input('Your user ID: ').strip()
    team = room = ''
    if platform != 'telegram':
        team = args.team or input('Workspace ID: ' if platform == 'slack' else 'Server ID: ').strip()
        room = args.channel or input('Channel ID: ').strip()
        pattern = r'[A-Z0-9]+' if platform == 'slack' else r'[0-9]+'
        if not all(re.fullmatch(pattern, value) for value in (team, room, sender)):
            raise ValueError('Enter the IDs shown by the chat service.')
    print(f'Only messages from {sender} in {team + " / " + room if room else "a private chat"} will reach Hermes.')
    token = prompt_secret('Bot token')
    app_token = prompt_secret('Slack Socket Mode app token') if platform == 'slack' else None
    try:
        asyncio.run(serve(manager.state / args.name, config, platform, sender, room, team, token, app_token))
    except (Exception, KeyboardInterrupt) as error:
        if isinstance(error, KeyboardInterrupt):
            return
        # Never expose transport errors containing a bot URL, request body or token.
        raise ValueError('Chat disconnected. Check the bot, access, network and running Hermes session. '
                         'Check saved chats before retrying an interrupted message.') from None
