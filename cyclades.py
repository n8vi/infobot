"""Private PM10 operations on the two TS2000 serial ports."""
import asyncio
import configparser
from dataclasses import dataclass, field
import ipaddress
import logging
from pathlib import Path
import re
import time

PORTS = (47, 48)
OUTLETS = set(range(1, 11))
ANSI = re.compile(rb'\x1b\[[0-?]*[ -/]*[@-~]')
PASSWORD = re.compile(rb'(?i)password: *\Z')
PROMPT = re.compile(rb'(?m)^[ \t]*\[root@[^\r\n\]]+\]# *\Z')
USAGE = 'Use status 47, status 48 4, status <name>, cycle 47 8 or cycle <name>.'


@dataclass(frozen=True)
class Controller:
    host: str
    port: int
    username: str
    password: str = field(repr=False)
    timeout: int
    key: str

    @classmethod
    def load(cls, path=Path(__file__).with_name('cyclades-config') / 'cyclades.conf'):
        cfg = configparser.ConfigParser(interpolation=None)
        try:
            with path.open(encoding='utf8') as stream:
                cfg.read_file(stream)
            c = cfg['cyclades']
            host = ipaddress.IPv4Address(c['host'])
            key = cfg['authorization']['companion_public_key'].lower()
            port, timeout = int(c['port']), int(c['timeout'])
            password = c['password']
            if (not host.is_private or not 1 <= port <= 65535 or not 1 <= timeout <= 30
                    or not re.fullmatch('[a-f0-9]{64}', key) or c['username'] != 'root'
                    or not password or password == 'REPLACE_WITH_YOUR_PASSWORD'
                    or not password.isascii() or not password.isprintable()):
                raise ValueError
            return cls(str(host), port, c['username'], password, timeout, key)
        except FileNotFoundError:
            return None
        except (OSError, configparser.Error, KeyError, ValueError):
            logging.warning('Cyclades disabled: unreadable or invalid cyclades.conf')
            return None

    async def run(self, conversation, action, args, stamp):
        if conversation != ('dm', self.key) or action not in ('cycle', 'status'):
            return None
        target = ' '.join(args)
        numeric = re.fullmatch(r'(47|48)(?: ([1-9]|10))?', target)
        if numeric:
            port = int(numeric[1])
            outlet = int(numeric[2]) if numeric[2] else None
            if action == 'cycle' and outlet is None:
                return USAGE
        elif not re.fullmatch(r'[a-zA-Z0-9_.-]+(?: [a-zA-Z0-9_.-]+)*', target) or not re.search('[a-zA-Z]', target):
            return USAGE

        def stale():
            return action == 'cycle' and (type(stamp) is not int or not -10 <= time.time()-stamp <= 60)

        expired = 'Cycle refused. Check companion clock and send a fresh request.'
        if stale():
            return expired
        submitted = False
        writer = None
        stage = "TCP connection"
        try:
            async with asyncio.timeout(40) as deadline:
                async def exchange(line, prompt=PROMPT):
                    if line is not None:
                        writer.write(line.encode('ascii') + b'\r\n')
                        await writer.drain()
                    return await read_prompt(reader, writer, prompt)

                # A stalled password prompt can be retried safely only before
                # sending the password or any PM10 command. Bound both attempts.
                loop = asyncio.get_running_loop()
                started = loop.time()
                for attempt in range(2):
                    end = min(started + 40, loop.time() + self.timeout)
                    try:
                        async with asyncio.timeout_at(end):
                            stage = "TCP connection"
                            reader, writer = await asyncio.open_connection(self.host, self.port)
                            stage = "login prompt"
                            await exchange(None, re.compile(rb'(?i)login: *\Z'))
                            # Older getty implementations may flush pending input
                            # while switching terminal modes after printing login:.
                            stage = "login settling delay"
                            await asyncio.sleep(min(1.0 if attempt else 0.35, self.timeout / 5))
                            stage = "password prompt"
                            await exchange(self.username, PASSWORD)
                        deadline.reschedule(end)
                        break
                    except TimeoutError:
                        if attempt or stage != "password prompt":
                            raise
                        writer.close()
                        logging.warning('TS2000 password prompt stalled. Reconnecting once before authentication')
                # Legacy login may flush input as it disables terminal echo.
                stage = "password settling delay"
                await asyncio.sleep(min(0.5, self.timeout / 5))
                stage = "shell prompt after password"
                await exchange(self.password)
                if not numeric or action == 'status':
                    rows = {}
                    for p in (port,) if numeric else PORTS:
                        stage = f"port {p} status response"
                        result = await exchange(f'pmCommand {p} status all')
                        stage = f"port {p} status parsing"
                        rows[p] = parse_table(result)
                    if not numeric:
                        matches = [(p, n) for p, table in rows.items() for n, (name, _) in table.items()
                                   if name.casefold() == target.casefold()]
                        if len(matches) != 1:
                            return 'Outlet name ambiguous.' if matches else 'Outlet name not found.'
                        port, outlet = matches[0]
                    if action == 'status':
                        return f'PM10 {port}\n' + '\n'.join(
                            f'{n} {name or "-"} {state}' for n, (name, state) in sorted(rows[port].items())
                            if outlet is None or n == outlet)
                if stale():
                    return expired
                command = f'pmCommand {port} cycle {outlet}'
                stage = "cycle response"
                submitted = True
                result = await exchange(command)
                lines = [s.strip() for s in result.splitlines() if s.strip() and s.strip() != command]
                if lines:
                    return '\n'.join(lines).replace(self.password, '[redacted]')
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError) as exc:
            # Only static stages and error types are safe to log. A server can echo credentials.
            reason = 'timeout' if isinstance(exc, TimeoutError) else type(exc).__name__
            logging.warning('TS2000 %s at %s', reason, stage)
            if not submitted:
                return f'TS2000 {reason} at {stage}. No cycle sent.'
        finally:
            if writer is not None:
                writer.close()
        return 'Cycle outcome unknown. Check status before retrying.'


async def read_prompt(reader, writer, prompt):
    """Accept server echo and suppress-go-ahead. Decline other options."""
    data = bytearray()
    while len(data) < 16384:
        try:
            byte = await reader.readexactly(1)
        except asyncio.CancelledError:
            if prompt is PASSWORD:
                # Only report protocol observations, never terminal contents.
                logging.warning('TS2000 waiting for password prompt: bytes=%d username_echo=%s login_repeated=%s',
                                len(data), b'root' in data, b'login:' in data.lower())
            elif prompt is PROMPT:
                logging.warning('TS2000 waiting for shell: nonblank_output=%s hash_seen=%s',
                                bool(data.strip()), b'#' in data)
            raise
        if byte == b'\xff':
            op = (await reader.readexactly(1))[0]
            if op in (251, 252, 253, 254):
                option = await reader.readexactly(1)
                if op in (251, 253):
                    reply = 252  # WONT
                    if op == 251:  # WILL
                        reply = 253 if option[0] in (1, 3) else 254
                    writer.write(bytes([255, reply]) + option)
            elif op == 250:
                await reader.readuntil(b'\xff\xf0')
            continue
        data.extend(byte)
        if byte in (b':', b'#'):
            # Terminal emulators hide CSI sequences and render Telnet CR NUL as CR.
            visible = ANSI.sub(b'', data).replace(b'\r\x00', b'\n').replace(b'\r', b'\n')
            if prompt is PROMPT and visible.lower().endswith((b'login:', b'password:')):
                raise PermissionError('login prompt repeated')
            match = prompt.search(visible)
            if match:
                return visible[:match.start()].decode('ascii')
    raise ValueError('oversized response')


def parse_table(result):
    """Both PM10 versions put the lock and power state after the optional name."""
    rows = {}
    for line in result.splitlines():
        if not re.match(r'\s*\d', line):
            continue
        match = re.fullmatch(r'\s*(\d+)\s+(.*?)(?<!\S)(Unlocked|Locked)\s+(ON|OFF)(?:\s+.*)?', line)
        if not match or int(match[1]) in rows:
            raise ValueError('invalid outlet row')
        rows[int(match[1])] = (' '.join(match[2].split()), ('Locked ' if match[3]=='Locked' else '') + match[4])
    if rows.keys() != OUTLETS:
        raise ValueError('incomplete status')
    return rows
