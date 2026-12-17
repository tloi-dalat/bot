import asyncio
import os
import signal

from bot.ai.tools import ToolError

ENV_KEYS = ('KUBERNETES_SERVICE_HOST', 'KUBERNETES_SERVICE_PORT', 'PATH', 'LANG', 'TZ')
MAX_BYTES = 2_000_000


class Shell:
    def __init__(self, workdir: str = '/tmp') -> None:
        self.workdir = workdir

    def env(self) -> dict[str, str]:
        env = {key: os.environ[key] for key in ENV_KEYS if key in os.environ}
        env.update({'HOME': '/tmp', 'TERM': 'dumb', 'PAGER': 'cat', 'KUBECTL_PAGER': 'cat'})
        return env

    async def run(self, command: str, timeout: float) -> tuple[int | None, str]:
        try:
            process = await asyncio.create_subprocess_exec(
                'bash', '-o', 'pipefail', '-c', command,
                cwd=self.workdir, env=self.env(), start_new_session=True,
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            )
        except OSError as error:
            raise ToolError(f'Could not start the shell: {error}') from error
        chunks: list[bytes] = []
        size = 0

        async def read() -> None:
            nonlocal size
            assert process.stdout is not None
            while chunk := await process.stdout.read(65536):
                if size < MAX_BYTES:
                    chunks.append(chunk[:MAX_BYTES - size])
                size += len(chunk)

        try:
            await asyncio.wait_for(asyncio.gather(read(), process.wait()), timeout)
            code: int | None = process.returncode
        except TimeoutError:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
            code = None
        out = b''.join(chunks).decode('utf-8', errors='replace')
        if size > MAX_BYTES:
            out += f'\n… output cut at {MAX_BYTES // 1_000_000} MB'
        return code, out
