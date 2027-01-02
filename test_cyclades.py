import asyncio
from pathlib import Path
import time
import unittest

from bot import Runner, inspect_admission
from core import Config
from cyclades import Controller, USAGE

KEY = 'ab' * 32
DM = ('dm', KEY)


class PowerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.names = {(47, 8): 'Starlink', (48, 4): 'GOES'}
        self.commands = []
        self.connections = self.stalls = 0
        self.flush_early = self.flush_password = False
        self.stall = self.reject = False
        self.drop = self.partial = False
        self.server = await asyncio.start_server(self.session, '127.0.0.1', 0)
        self.pm = Controller('127.0.0.1', self.server.sockets[0].getsockname()[1],
                             'root', 'secret', 2, KEY)

    async def asyncTearDown(self):
        self.server.close()
        await self.server.wait_closed()

    async def session(self, reader, writer):
        try:
            writer.write(b'\xff\xfb\x01\xff\xfb\x03\xff\xfd\x18Louis login: ')
            if self.flush_early:
                try:
                    await asyncio.wait_for(reader.readline(), timeout=0.15)
                except TimeoutError:
                    pass
                else:
                    await reader.read()
                    return
            if await reader.readline() != b'\xff\xfd\x01\xff\xfd\x03\xff\xfc\x18root\r\n':
                return
            self.connections += 1
            if self.connections <= self.stalls:
                await reader.read()
                return
            writer.write(b'Password: ')
            if self.flush_password:
                try:
                    await asyncio.wait_for(reader.readline(), timeout=0.2)
                except TimeoutError:
                    pass
                else:
                    await reader.read()
                    return
            if await reader.readline() != b'secret\r\n':
                return
            if self.stall:
                await reader.read()
                return
            if self.reject:
                writer.write(b'secret\r\nLogin incorrect\r\nLouis login: ')
                return
            prompt = b'\r\x00\x1b[0m[root@Louis /root]# '
            writer.write(prompt)
            while line := await reader.readline():
                cmd = line.decode().strip()
                self.commands.append(cmd)
                writer.write(line)
                _, port, action, outlet = cmd.split()
                if action == 'cycle':
                    if self.drop:
                        return
                    writer.write(f'{outlet}: Outlet turned off.\r\n{outlet}: Outlet turned on.'.encode())
                else:
                    writer.write(b'Outlet Name Status\r\n')
                    for n in range(1, 11):
                        if self.partial and port == '48' and n == 10:
                            continue
                        name = self.names.get((int(port), n), '')
                        suffix = '\t\t0.50' if port == '47' else '0.5\t\t'
                        writer.write(f' {n}\t{name:16}\tUnlocked ON\t{suffix}\r\n'.encode())
                writer.write(prompt)
        finally:
            writer.close()

    async def request(self, text):
        action, *args = text.split()
        return await self.pm.run(DM, action, args, int(time.time()))

    async def test_live_lookup(self):
        self.assertEqual(await self.request('cycle STARLINK'), '8: Outlet turned off.\n8: Outlet turned on.')
        self.assertEqual(self.commands, ['pmCommand 47 status all', 'pmCommand 48 status all', 'pmCommand 47 cycle 8'])
        self.names = {(48, 1): 'Starlink'}
        self.assertEqual(await self.request('status starlink'), 'PM10 48\n1 Starlink ON')
        self.assertIn('10 - ON', await self.request('status 47'))
        self.assertIn('1 Starlink ON', await self.request('status 48 1'))

    async def test_fail_closed(self):
        self.names[48, 1] = 'STARLINK'
        self.assertIn('ambiguous', await self.request('cycle starlink'))
        self.assertIn('not found', await self.request('cycle missing'))
        self.partial = True
        self.assertIn('No cycle', await self.request('cycle goes'))
        self.assertFalse(any('cycle' in cmd for cmd in self.commands))

    async def test_login_input_flush(self):
        self.flush_early = True
        self.assertIn('GOES ON', await self.request('status goes'))
        self.assertEqual(self.connections, 1)

    async def test_password_prompt_reconnect(self):
        from dataclasses import replace
        self.pm = replace(self.pm, timeout=0.3)
        self.stalls = 1
        self.assertIn('turned on', await self.request('cycle 48 4'))
        self.assertEqual(self.connections, 2)
        self.assertEqual(self.commands, ['pmCommand 48 cycle 4'])

    async def test_password_prompt_retry_limit(self):
        from dataclasses import replace
        self.pm = replace(self.pm, timeout=0.2)
        self.stalls = 3
        with self.assertLogs(level='WARNING') as logs:
            self.assertIn('timeout at password prompt', await self.request('cycle 48 4'))
        self.assertIn('username_echo=False', str(logs.output))
        self.assertNotIn('secret', str(logs.output))
        self.assertEqual(self.connections, 2)
        self.assertFalse(self.commands)

    async def test_password_input_flush(self):
        self.flush_password = True
        self.assertIn('GOES ON', await self.request('status 48'))
        self.assertEqual(self.commands, ['pmCommand 48 status all'])

    async def test_shell_timeout(self):
        from dataclasses import replace
        self.pm = replace(self.pm, timeout=0.2)
        self.stall = True
        with self.assertLogs(level='WARNING') as logs:
            self.assertIn('timeout at shell prompt', await self.request('status 47'))
        self.assertIn('nonblank_output=False hash_seen=False', str(logs.output))
        self.assertNotIn('secret', str(logs.output))
        self.assertEqual(self.connections, 1)
        self.assertFalse(self.commands)

    async def test_login_rejected(self):
        self.reject = True
        with self.assertLogs(level='WARNING') as logs:
            text = await self.request('cycle 48 4')
        self.assertIn('PermissionError at shell prompt', text)
        self.assertNotIn('secret', text + str(logs.output))
        self.assertFalse(self.commands)

    async def test_no_retry(self):
        self.stall = self.reject = False
        self.drop = True
        self.assertIn('unknown', await self.request('cycle 48 4'))
        self.assertEqual(self.commands, ['pmCommand 48 cycle 4'])

    async def test_rejections(self):
        for text in ('cycle 48', 'cycle 49 2', 'cycle 47 11', 'cycle 47 0', 'cycle foo;id'):
            self.assertEqual(await self.request(text), USAGE)
        for stamp in (None, 0, int(time.time())+60):
            self.assertIn('refused', await self.pm.run(DM, 'cycle', ['48','1'], stamp))
        self.assertIsNone(await self.pm.run(('channel', KEY), 'status', ['47'], None))
        self.assertFalse(self.commands)

    def test_admission(self):
        runner = object.__new__(Runner)
        runner.config = Config()
        runner.cyclades = self.pm
        def admit(text, key=KEY):
            return runner.inspect_dm_admission(dict(text=text, pubkey_prefix=key[:12]), {key:{}}, time.time())[0]
        self.assertEqual(admit('status'), (KEY, ('status', [])))
        self.assertEqual(admit('status goes'), (KEY, ('pm_status', ['goes'])))
        self.assertEqual(admit('cycle 48 4'), (KEY, ('pm_cycle', ['48','4'])))
        for text in ('cycle goes', 'status 47'):
            self.assertIsNone(admit(text, KEY[:12]+'cd'*26))
            self.assertIsNone(inspect_admission(dict(channel_idx=0,text='a: '+text),0,0)[0])
        runner.cyclades = None
        self.assertIsNone(admit('cycle goes'))
        self.assertIsNone(Controller.load(Path(__file__).parent/'cyclades-config/cyclades.conf.example'))
