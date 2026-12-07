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


async def command(*args, data=None, env=None, check=True, cwd=None):
    process = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, env=env, cwd=cwd,
    )
    out, err = await asyncio.wait_for(process.communicate(data), 50)
    if check and process.returncode:
        raise RuntimeError(f"{args[0]} failed: {err.decode()}")
    return process.returncode, out


async def test(bootleg, image, overlay=False):
    protocol = 'bootleg-sync-overlay-v1' if overlay else 'bootleg-sync-v1'
    container = f"bootleg-sync-{uuid.uuid4().hex[:12]}"
    replica = f'{container}-replica'
    registrations = {name: asyncio.Event() for name in (container, replica)}
    agents = {}
    submissions = 0
    simulate_unknown = False

    async def agent(request):
        assert protocol in request.headers['Sec-WebSocket-Protocol'].split(', ')
        assert request.headers['Authorization'] == 'Bearer project_sync-fixture'
        socket = web.WebSocketResponse(protocols=[protocol])
        await socket.prepare(request)
        registration = await socket.receive_json(timeout=5)
        assert registration['type'] == 'register'
        snapshot = {k: registration[k] for k in (
            'project_id', 'container_id', 'display_name', 'build_commit', 'build_dirty',
            'platform', 'agent_version', 'runtime', 'application_state',
        )}
        name = snapshot['display_name']
        session = SESSION if name == container else SESSION[:-1] + '1'
        snapshot.update(smuggler_session_id=session, presence='connected',
                        first_seen_at=TIME, last_seen_at=TIME)
        replies = asyncio.Queue()
        agents[snapshot['container_id']] = (snapshot, socket, replies)
        await socket.send_json(dict(type='registered', smuggler_session_id=session,
                                    heartbeat_interval_seconds=15, lease_timeout_seconds=45,
                                    notices=[], server_time=TIME))
        registrations[name].set()
        async for frame in socket:
            message = frame.json()
            if message['type'] == 'heartbeat':
                await socket.send_json(dict(type='heartbeat_ack', smuggler_session_id=session,
                                            server_time=TIME))
            else:
                await replies.put(message)
        return socket

    def response(value):
        return web.json_response(value, headers={'Bootleg-Protocol-Version': '1'})

    async def discover(request):
        assert request.headers['Authorization'] == 'Bearer device_sync-fixture'
        snapshots = [entry[0] for entry in agents.values()]
        if len(snapshots) == 2 and 'cursor' not in request.query:
            return response(dict(items=snapshots[:1], next_cursor='replica', server_time=TIME))
        return response(dict(items=snapshots[-1:], next_cursor=None, server_time=TIME))

    async def submit(request):
        nonlocal submissions
        submissions += 1
        assert request.headers['Bootleg-Client'] == 'cli'
        assert request.headers['Bootleg-Protocol-Version'] == '1'
        assert request.headers['Authorization'] == 'Bearer device_sync-fixture'
        snapshot, agent_socket, replies = agents[request.match_info['container']]
        session = snapshot['smuggler_session_id']
        assert request.headers['Content-Type'] == 'application/json'
        payload = await request.json()
        assert payload['smuggler_session_id'] == session
        sync_id = f'sync-fixture-{submissions}'
        if simulate_unknown:
            return response(dict(sync_id=sync_id, status='unknown'))
        await agent_socket.send_json(dict(type='sync', sync_id=sync_id, **payload))
        reply = await asyncio.wait_for(replies.get(), 20)
        assert reply == dict(type='sync_result', sync_id=sync_id, smuggler_session_id=session,
                             status=reply['status'])
        return response(dict(sync_id=sync_id, status=reply['status']))

    app = web.Application(client_max_size=12 * 1024)
    app.router.add_get('/api/v1/agent/connect', agent)
    app.router.add_get(f'/api/v1/projects/{PROJECT}/instances', discover)
    app.router.add_get(f'/api/v1/projects/{PROJECT}/sync-targets', discover)
    app.router.add_post(f'/api/v1/projects/{PROJECT}/instances/{{container}}/sync', submit)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', port=0)
    await site.start()
    port = runner.addresses[0][1]
    origin = f'http://127.0.0.1:{port}'
    host = os.environ.get('SYNC_TEST_DOCKER_HOST', 'host.docker.internal')
    repo_dir = tempfile.TemporaryDirectory()
    repo = Path(repo_dir.name)

    async def git(*args):
        return (await command('git', '-c', 'user.name=Sync Fixture', '-c',
                              'user.email=sync@example.test', *args, cwd=repo))[1].decode().strip()

    await git('init', '-q')
    (repo / 'app').mkdir()
    (repo / 'app/hello').write_text('original')
    (repo / 'app/remove').write_text('restore me')
    await git('add', '.')
    await git('commit', '-qm', 'build')
    baseline = await git('rev-parse', 'HEAD')
    async def start(name, commit):
        await command('docker', 'run', '-d', '--name', name, '--tmpfs', '/work',
                      '--tmpfs', '/work/other-mount', '--workdir', '/work',
                      '-e', f'BOOTLEG_API_URL=http://{host}:{port}', '-e', 'BOOTLEG_ALLOW_INSECURE=true',
                      '-e', f'BOOTLEG_PROJECT_ID={PROJECT}', '-e', 'BOOTLEG_PROJECT_TOKEN=project_sync-fixture',
                      '-e', f'BOOTLEG_INSTANCE_NAME={name}',
                      '-e', f'BOOTLEG_BUILD_COMMIT={commit}', '-e', 'BOOTLEG_BUILD_DIRTY=false',
                      '-e', 'BOOTLEG_SYNC_ENABLED=true', image)
        try:
            await asyncio.wait_for(registrations[name].wait(), 10)
        except asyncio.TimeoutError:
            raise RuntimeError((await command('docker', 'logs', name))[1].decode()) from None

    try:
        await start(container, baseline)
        snapshot = next(iter(agents.values()))[0]

        async def inside(*args, target=container):
            return (await command('docker', 'exec', target, *args))[1]

        env = dict(os.environ, BOOTLEG_USER_TOKEN='device_sync-fixture', BOOTLEG_USER_TOKEN_ORIGIN=origin)
        if overlay:
            await inside('mkdir', '/work/app')
            await inside('sh', '-c', 'printf original >app/hello; printf "restore me" >app/remove')
            (repo / '.bootleg.json').write_text(json.dumps({'project_id': PROJECT, 'api_url': origin}))
            cli = [bootleg, '--allow-http', '--json', 'sync']

            async def sync_repo(status):
                code, out = await command(*cli, env=env, cwd=repo, check=False)
                expected = 0 if status == 'applied' else 1
                assert code == expected, out
                targets = json.loads(out)['targets']
                assert len(targets) == len(agents) and all(t['status'] == status for t in targets), targets

            # A committed change plus staged and unstaged edits, an untracked
            # addition, and an unstaged delete are one working-tree overlay.
            (repo / 'app/hello').write_text('committed')
            await git('commit', '-qam', 'newer head')
            replica_baseline = await git('rev-parse', 'HEAD')
            await start(replica, replica_baseline)
            await inside('mkdir', '/work/app', target=replica)
            await inside('sh', '-c', 'printf committed >app/hello; printf "restore me" >app/remove', target=replica)
            (repo / 'app/hello').write_text('staged')
            await git('add', 'app/hello')
            (repo / 'app/hello').write_text('unstaged')
            (repo / 'app/remove').unlink()
            (repo / 'app/new').write_text('added')
            await sync_repo('applied')
            assert await inside('cat', '/work/app/hello') == b'unstaged'
            assert await inside('cat', '/work/app/hello', target=replica) == b'unstaged'
            assert await inside('cat', '/work/app/new') == b'added'
            await inside('test', '!', '-e', '/work/app/remove')
            await inside('test', '!', '-e', '/work/.bootleg.json')
            (repo / 'app/hello').write_text('second sync')
            await sync_repo('applied')
            assert await inside('cat', '/work/app/hello') == b'second sync'
            await sync_repo('applied')  # idempotent, including the already-absent delete
            (repo / 'app/new').unlink()
            await git('restore', '--source', baseline, '--worktree', 'app/hello', 'app/remove')
            await sync_repo('applied')  # empty overlay restores build state
            assert await inside('cat', '/work/app/hello') == b'original'
            assert await inside('cat', '/work/app/hello', target=replica) == b'original'
            await git('restore', '--source', replica_baseline, '--worktree', 'app/hello')
            await sync_repo('applied')  # restores the replica's different original
            assert await inside('cat', '/work/app/hello', target=replica) == b'committed'
            assert await inside('cat', '/work/app/remove') == b'restore me'
            await inside('test', '!', '-e', '/work/app/new')
            await git('checkout', '--orphan', 'unrelated')
            await git('add', 'app')
            await git('commit', '-qm', 'unrelated history')
            before = submissions
            code, out = await command(*cli, env=env, cwd=repo, check=False)
            assert code == 1 and 'ancestor of HEAD' in json.loads(out)['error']['message'], out
            assert submissions == before
            return

        with tempfile.TemporaryDirectory() as tmp:
            cli = [bootleg, '--api-url', origin, '--allow-http', '--json', '--config',
                   str(Path(tmp) / 'bootleg.json'), 'sync-upload', '--project-id', PROJECT,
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
        repo_dir.cleanup()
        await command('docker', 'rm', '-f', container, replica, check=False)
        await runner.cleanup()
    print('CLI + Smuggler sync acceptance passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', required=True)
    parser.add_argument('--image', required=True)
    args = parser.parse_args()
    executable = str(Path(args.cli).resolve())
    asyncio.run(test(executable, args.image))
    asyncio.run(test(executable, args.image, overlay=True))
    print('Repository sync acceptance passed')
