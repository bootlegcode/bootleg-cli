# /// script
# requires-python = ">=3.10"
# dependencies = ["aiohttp>=3.11,<4"]
# ///
"""Exercise both actual executables against an isolated sync-v1 relay fixture.

Run with uv. The Docker host must be able to reach the fixture on the host via
host.docker.internal (override SYNC_TEST_DOCKER_HOST if needed).
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import uuid

from aiohttp import web

PROJECT = "project_6m8x91b0349vbrq30fxn997q5s"
SESSION = "smuggler_session_00000000008008000000000000"
TIME = "2026-01-01T00:00:00Z"


async def command(*args, data=None, env=None, check=True):
    process = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=env,
    )
    out, err = await asyncio.wait_for(process.communicate(data), 50)
    if check and process.returncode:
        raise RuntimeError(f"{args[0]} failed: {err.decode()}")
    return process.returncode, out


async def test(bootleg, image):
    container = f"bootleg-sync-{uuid.uuid4().hex[:12]}"
    registered = asyncio.Event()
    replies = asyncio.Queue()
    submissions = 0
    simulate_unknown = False
    agent_socket = None
    snapshot = None

    async def agent(request):
        nonlocal agent_socket, snapshot
        assert request.headers['Sec-WebSocket-Protocol'] == 'bootleg-sync-v1'
        assert request.headers['Authorization'] == 'Bearer project_sync-fixture'
        socket = web.WebSocketResponse(protocols=['bootleg-sync-v1'])
        await socket.prepare(request)
        registration = await socket.receive_json(timeout=5)
        assert registration['type'] == 'register'
        snapshot = {k: registration[k] for k in (
            'project_id', 'container_id', 'display_name', 'build_commit', 'build_dirty',
            'platform', 'agent_version', 'runtime', 'application_state',
        )}
        snapshot.update(smuggler_session_id=SESSION, presence='connected',
                        first_seen_at=TIME, last_seen_at=TIME)
        await socket.send_json(dict(type='registered', smuggler_session_id=SESSION,
                                    heartbeat_interval_seconds=15, lease_timeout_seconds=45,
                                    notices=[], server_time=TIME))
        agent_socket = socket
        registered.set()
        async for frame in socket:
            message = frame.json()
            if message['type'] == 'heartbeat':
                await socket.send_json(dict(type='heartbeat_ack', smuggler_session_id=SESSION,
                                            server_time=TIME))
            else:
                await replies.put(message)
        return socket

    def response(value):
        return web.json_response(value, headers={'Bootleg-Protocol-Version': '1'})

    async def discover(request):
        assert request.headers['Authorization'] == 'Bearer device_sync-fixture'
        return response(dict(items=[snapshot], next_cursor=None, server_time=TIME))

    async def submit(request):
        nonlocal submissions
        submissions += 1
        assert request.headers['Bootleg-Client'] == 'cli'
        assert request.headers['Bootleg-Protocol-Version'] == '1'
        assert request.headers['Authorization'] == 'Bearer device_sync-fixture'
        assert request.raw_path == f"/api/v1/projects/{PROJECT}/instances/{snapshot['container_id']}/sync"
        assert request.headers['Content-Type'] == 'application/json'
        payload = await request.json()
        assert payload['smuggler_session_id'] == SESSION
        sync_id = f'sync-fixture-{submissions}'
        if simulate_unknown:
            return response(dict(sync_id=sync_id, status='unknown'))
        await agent_socket.send_json(dict(type='sync', sync_id=sync_id, **payload))
        reply = await asyncio.wait_for(replies.get(), 20)
        assert reply == dict(type='sync_result', sync_id=sync_id, smuggler_session_id=SESSION,
                             status=reply['status'])
        return response(dict(sync_id=sync_id, status=reply['status']))

    app = web.Application(client_max_size=12 * 1024)
    app.router.add_get('/api/v1/agent/connect', agent)
    app.router.add_get(f'/api/v1/projects/{PROJECT}/instances', discover)
    app.router.add_post(f'/api/v1/projects/{PROJECT}/instances/{{container}}/sync', submit)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', port=0)
    await site.start()
    port = runner.addresses[0][1]
    origin = f'http://127.0.0.1:{port}'
    host = os.environ.get('SYNC_TEST_DOCKER_HOST', 'host.docker.internal')
    try:
        await command('docker', 'run', '-d', '--name', container, '--tmpfs', '/work',
                      '--tmpfs', '/work/other-mount', '--workdir', '/work',
                      '-e', f'BOOTLEG_API_URL=http://{host}:{port}', '-e', 'BOOTLEG_ALLOW_INSECURE=true',
                      '-e', f'BOOTLEG_PROJECT_ID={PROJECT}', '-e', 'BOOTLEG_PROJECT_TOKEN=project_sync-fixture',
                      '-e', 'BOOTLEG_SYNC_ENABLED=true', image)
        try:
            await asyncio.wait_for(registered.wait(), 10)
        except asyncio.TimeoutError:
            raise RuntimeError((await command('docker', 'logs', container))[1].decode()) from None

        async def inside(*args):
            return (await command('docker', 'exec', container, *args))[1]

        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, BOOTLEG_USER_TOKEN='device_sync-fixture', BOOTLEG_USER_TOKEN_ORIGIN=origin)
            cli = [bootleg, '--api-url', origin, '--allow-http', '--json', '--config',
                   str(Path(tmp) / 'bootleg.json'), 'sync', '--project-id', PROJECT,
                   '--container-id', snapshot['container_id'], '--changes', '-']

            async def sync(changes, status):
                code, out = await command(*cli, data=json.dumps(changes).encode(), env=env, check=False)
                assert code == (0 if status == 'applied' else 1), out
                assert json.loads(out)['status'] == status

            await inside('mkdir', '/work/app')
            await inside('ln', '-s', '/tmp', '/work/escape')
            hello = 'hello café\r\n'
            digest = hashlib.sha256(hello.encode()).hexdigest()
            put = dict(op='put', path='app/hello', expected_sha256=None, text=hello)
            await sync([put], 'applied')
            assert await inside('cat', '/work/app/hello') == hello.encode()
            await sync([dict(put, path='app/new'), dict(op='delete', path='app/hello', expected_sha256='a' * 64)], 'rejected')
            await inside('test', '!', '-e', '/work/app/new')
            await sync([dict(put, path='escape/file')], 'rejected')
            await sync([dict(put, path='other-mount/file')], 'rejected')
            await inside('mkfifo', '/work/app/pipe')
            await sync([dict(op='delete', path='app/pipe', expected_sha256=digest)], 'rejected')
            await inside('ln', '/work/app/hello', '/work/app/alias')
            await sync([dict(put, expected_sha256=digest, text='replacement')], 'rejected')
            await inside('rm', '/work/app/alias')
            await sync([dict(put, expected_sha256=digest, text='replacement')], 'applied')
            assert await inside('cat', '/work/app/hello') == b'replacement'
            replaced = hashlib.sha256(b'replacement').hexdigest()
            await sync([dict(op='delete', path='app/hello', expected_sha256=replaced), dict(put, path='app/new')], 'applied')
            await inside('test', '!', '-e', '/work/app/hello')
            assert await inside('cat', '/work/app/new') == hello.encode()
            simulate_unknown = True
            before = submissions
            await sync([dict(put, path='app/ambiguous')], 'unknown')
            assert submissions == before + 1
            code, out = await command(*cli, '--session-id', 'smuggler_session_00000000008008000000000001',
                                      data=json.dumps([put]).encode(), env=env, check=False)
            assert code == 1 and 'no longer matches discovery' in json.loads(out)['error']['message']
            assert submissions == before + 1
    finally:
        await command('docker', 'rm', '-f', container, check=False)
        await runner.cleanup()
    print('CLI + Smuggler sync acceptance passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', required=True)
    parser.add_argument('--image', required=True)
    args = parser.parse_args()
    asyncio.run(test(args.cli, args.image))
