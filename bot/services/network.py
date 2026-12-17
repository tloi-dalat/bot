import asyncio
import time
from urllib.parse import urlsplit

import aiohttp
import dns.asyncresolver
import dns.exception
import dns.resolver

from bot.ai.tools import ToolError

RECORD_TYPES = ['A', 'AAAA', 'CNAME', 'MX', 'NS', 'SRV', 'TXT', 'PTR', 'SOA']
SHOWN_HEADERS = ('server', 'content-type', 'content-length', 'location', 'cf-ray', 'cache-control')


def _ms(start: float) -> str:
    return f'{(time.monotonic() - start) * 1000:.0f} ms'


async def dns_lookup(name: str, record_type: str = 'A', server: str | None = None, timeout: float = 5) -> str:
    record_type = record_type.upper()
    if record_type not in RECORD_TYPES:
        raise ToolError(f'Record type must be one of {", ".join(RECORD_TYPES)}.')
    resolver = dns.asyncresolver.Resolver()
    if server:
        resolver.nameservers = [server]
    resolver.lifetime = timeout
    start = time.monotonic()
    try:
        answer = await resolver.resolve(name, record_type, search=True)
    except dns.resolver.NXDOMAIN:
        return f'{name} {record_type}: NXDOMAIN (does not exist) after {_ms(start)}'
    except dns.resolver.NoAnswer:
        return f'{name} {record_type}: no {record_type} records after {_ms(start)}'
    except dns.exception.Timeout:
        return f'{name} {record_type}: timed out after {timeout:.0f}s (nameservers {", ".join(resolver.nameservers)})'
    except (dns.exception.DNSException, ValueError) as error:
        return f'{name} {record_type}: {type(error).__name__}: {error}'
    via = answer.nameserver or 'default'
    rows = [f'{answer.qname} {record_type} via {via} in {_ms(start)}, TTL {answer.rrset.ttl}']
    rows += [f'  {item.to_text()}' for item in answer]
    return '\n'.join(rows)


async def tcp_check(host: str, port: int, timeout: float = 5) -> str:
    start = time.monotonic()
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    except TimeoutError:
        return f'{host}:{port}: no answer within {timeout:.0f}s (filtered or down)'
    except ConnectionRefusedError:
        return f'{host}:{port}: refused (nothing listening) after {_ms(start)}'
    except OSError as error:
        return f'{host}:{port}: {error.strerror or error} after {_ms(start)}'
    peer = writer.get_extra_info('peername')
    writer.close()
    try:
        await writer.wait_closed()
    except OSError:
        pass
    return f'{host}:{port}: open ({peer[0] if peer else host}) in {_ms(start)}'


async def http_check(
    session: aiohttp.ClientSession, url: str, method: str = 'GET', timeout: float = 10, body_chars: int = 500,
) -> tuple[str, str]:
    parts = urlsplit(url)
    if parts.scheme not in ('http', 'https') or not parts.hostname:
        raise ToolError('The URL must start with http:// or https://.')
    method = method.upper()
    if method not in ('GET', 'HEAD'):
        raise ToolError('Only GET and HEAD are allowed.')
    start = time.monotonic()
    try:
        async with session.request(
            method, url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=timeout),
        ) as response:
            body = ''
            if method == 'GET':
                raw = await response.content.read(body_chars * 4)
                body = raw.decode('utf-8', errors='replace')[:body_chars]
            headers = [f'  {name}: {response.headers[name]}' for name in SHOWN_HEADERS if name in response.headers]
            head = f'{method} {url}: HTTP {response.status} {response.reason} in {_ms(start)}'
            return '\n'.join([head, *headers]), body
    except TimeoutError:
        return f'{method} {url}: no response within {timeout:.0f}s', ''
    except aiohttp.ClientError as error:
        return f'{method} {url}: {type(error).__name__}: {error}', ''
