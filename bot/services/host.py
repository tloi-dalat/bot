import asyncio
import os
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kubernetes import client

from bot.ai.tools import ToolError
from bot.services.kube import Kube

NAMESPACE_FILE = '/var/run/secrets/kubernetes.io/serviceaccount/namespace'
PULL_GRACE = 90
POLL = 1.0
START_FAILURES = ('ErrImagePull', 'ImagePullBackOff', 'CreateContainerError', 'InvalidImageName')
PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'


def own_namespace(default: str = 'platform') -> str:
    try:
        return Path(NAMESPACE_FILE).read_text().strip() or default
    except OSError:
        return default


def host_pod(name: str, node: str, image: str, command: str, timeout: int) -> client.V1Pod:
    env = {'PATH': PATH, 'LANG': 'C.UTF-8', 'TERM': 'dumb', 'PAGER': 'cat', 'SYSTEMD_PAGER': 'cat', 'HOME': '/root'}
    container = client.V1Container(
        name='host',
        image=image,
        image_pull_policy='IfNotPresent',
        command=['chroot', '/host', 'timeout', '-k', '5', str(timeout), '/bin/sh', '-c', command],
        env=[client.V1EnvVar(name=key, value=value) for key, value in env.items()],
        security_context=client.V1SecurityContext(
            privileged=True, run_as_user=0, run_as_group=0, run_as_non_root=False,
        ),
        volume_mounts=[client.V1VolumeMount(name='host', mount_path='/host')],
        resources=client.V1ResourceRequirements(
            requests={'cpu': '10m', 'memory': '16Mi'}, limits={'cpu': '500m', 'memory': '256Mi'},
        ),
    )
    return client.V1Pod(
        metadata=client.V1ObjectMeta(
            name=name,
            labels={'app.kubernetes.io/managed-by': 'bot', 'app.kubernetes.io/component': 'host-command'},
        ),
        spec=client.V1PodSpec(
            node_name=node,
            host_pid=True,
            host_network=True,
            host_ipc=True,
            restart_policy='Never',
            automount_service_account_token=False,
            enable_service_links=False,
            termination_grace_period_seconds=0,
            active_deadline_seconds=timeout + PULL_GRACE,
            tolerations=[client.V1Toleration(operator='Exists')],
            containers=[container],
            volumes=[client.V1Volume(name='host', host_path=client.V1HostPathVolumeSource(path='/'))],
        ),
    )


def _waiting_problem(pod: Any) -> str | None:
    for status in (pod.status.container_statuses or []) if pod.status else []:
        waiting = status.state.waiting if status.state else None
        if waiting and waiting.reason in START_FAILURES:
            return f'{waiting.reason}: {waiting.message or ""}'.strip()
    return None


def _exit_code(pod: Any) -> int | None:
    for status in (pod.status.container_statuses or []) if pod.status else []:
        terminated = status.state.terminated if status.state else None
        if terminated is not None:
            return terminated.exit_code
    return None


class Host:
    def __init__(self, kube: Callable[[], Kube], namespace: str | None = None, pod_name: str | None = None) -> None:
        self._kube = kube
        self.namespace = namespace or own_namespace()
        self.pod_name = pod_name or os.environ.get('HOSTNAME', '')
        self._image = ''

    async def image(self) -> str:
        if not self._image:
            if not self.pod_name:
                raise ToolError('Cannot tell which pod the bot runs in, so there is no image for the host pod.')
            pod = await self._kube().read_pod(self.namespace, self.pod_name)
            self._image = pod.spec.containers[0].image
        return self._image

    async def nodes(self) -> list[str]:
        return [node.metadata.name for node in await self._kube().nodes()]

    async def pick_node(self, node: str = '') -> str:
        names = await self.nodes()
        if node:
            if node not in names:
                raise ToolError(f'No node named {node}. Nodes: {", ".join(names)}.')
            return node
        if len(names) != 1:
            raise ToolError(f'Say which node to use: {", ".join(names)}.')
        return names[0]

    async def run(self, command: str, node: str, timeout: int) -> tuple[int | None, str]:
        kube = self._kube()
        image = await self.image()
        name = f'bot-host-{secrets.token_hex(4)}'
        await kube.create_pod(self.namespace, host_pod(name, node, image, command, timeout))
        try:
            deadline = time.monotonic() + timeout + PULL_GRACE
            while True:
                pod = await kube.read_pod(self.namespace, name)
                phase = pod.status.phase if pod.status else None
                if phase in ('Succeeded', 'Failed'):
                    break
                problem = _waiting_problem(pod)
                if problem:
                    raise ToolError(f'The host pod could not start: {problem}')
                if time.monotonic() > deadline:
                    return None, f'still running after {timeout}s; stopped'
                await asyncio.sleep(POLL)
            code = _exit_code(pod)
            try:
                out = await kube.pod_logs(self.namespace, name)
            except ToolError as error:
                out = f'(could not read the output: {error})'
            return (None if code == 124 else code), out
        finally:
            try:
                await kube.delete_pod(self.namespace, name)
            except ToolError:
                pass
