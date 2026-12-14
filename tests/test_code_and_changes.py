import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bot.ai.tools import Toolbox
from bot.features.oncall.code_tools import build_code_tools
from bot.insights.changes import describe, format_changes, recent_changes, source_repo, tag_ref
from bot.services.repos import Repo, Repos, is_secret_path
from tests.test_oncall_tools import settings


def git(path, *args):
    return subprocess.run(['git', '-C', str(path), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(path, message, files):
    for name, content in files.items():
        target = path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    git(path, 'add', '-A')
    git(path, '-c', 'user.name=quan', '-c', 'user.email=q@example.com', 'commit', '-q', '-m', message)
    return git(path, 'rev-parse', 'HEAD')


class FakeGitHub:
    enabled = True

    async def token(self):
        return 'token'


@pytest.fixture
def repos(tmp_path):
    app = tmp_path / 'online-judge'
    app.mkdir()
    git(app, 'init', '-q', '-b', 'main')
    first = commit(app, 'feat: add judge', {
        'judge/worker.py': 'def judge_submission(sub):\n    return sub\n',
        'dmoj/local_settings.py': 'SECRET_KEY = "x"\n',
    })
    second = commit(app, 'fix: retry judge', {'judge/worker.py': 'def judge_submission(sub):\n    return retry(sub)\n'})
    git(app, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
    control = tmp_path / 'control-plane'
    control.mkdir()
    git(control, 'init', '-q', '-b', 'main')
    values = 'clusters/development/online-judge/site/values.yaml'
    template = 'image:\n  repository: ghcr.io/org/online-judge-site\n  tag: {}\n'
    commit(control, 'feat: site', {values: template.format(f'main-{first[:7]}')})
    bump = commit(
        control,
        f'[BOT] development/online-judge: site → main-{second[:7]}\n\n'
        f'Requested by quan from org/online-judge@{second}',
        {values: template.format(f'main-{second[:7]}')},
    )
    git(control, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
    store = Repos(FakeGitHub(), str(tmp_path), ())
    store.repos = {
        'online-judge': Repo('online-judge', 'main', app, ready=True),
        'control-plane': Repo('control-plane', 'main', control, ready=True),
    }
    return SimpleNamespace(store=store, bump=bump, first=first, second=second)


class FakeKube:
    def __init__(self, revision):
        self.revision = revision

    async def argocd_applications(self, namespace):
        when = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat().replace('+00:00', 'Z')
        old = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat().replace('+00:00', 'Z')
        return [{
            'metadata': {'name': 'online-judge-site'},
            'status': {'history': [
                {'revision': 'abc', 'deployedAt': old},
                {'revision': self.revision, 'deployedAt': when},
            ]},
        }]


def test_helpers():
    assert tag_ref('main-a1072c1') == 'a1072c1'
    assert tag_ref('0.11.0') == '0.11.0'
    assert tag_ref('latest') is None
    assert source_repo('ghcr.io/org/online-judge-site', ['online-judge', 'judge-server']) == 'online-judge'
    assert source_repo('ghcr.io/org/platform-bot', ['bot', 'online-judge']) == 'bot'
    assert is_secret_path('dmoj/local_settings.py') and is_secret_path('.env') and is_secret_path('a/b.pem')
    assert not is_secret_path('.env.example') and not is_secret_path('judge/worker.py')


async def test_describe_bot_commit(repos):
    revision = await describe(repos.store, 'control-plane', repos.bump)
    assert revision.title.startswith('[BOT] development/online-judge')
    assert revision.author == 'quan'
    image = revision.images[0]
    assert (image.old, image.new, image.repo) == (f'main-{repos.first[:7]}', f'main-{repos.second[:7]}', 'online-judge')
    assert len(image.commits) == 1 and 'fix: retry judge' in image.commits[0]


async def test_recent_changes_uses_argocd_window(repos):
    revisions = await recent_changes(FakeKube(repos.bump), repos.store, 'argocd', 'control-plane', 24)
    assert [r.sha for r in revisions] == [repos.bump]
    text = format_changes(revisions, 24)
    assert 'online-judge-site' in text and 'fix: retry judge' in text


async def test_code_tools(repos):
    services = SimpleNamespace(repos=repos.store, kube=FakeKube(repos.bump))
    box = Toolbox(build_code_tools(services, settings()))
    found = await box.call('search_code', {'repo': 'online-judge', 'pattern': 'judge_submission|SECRET_KEY'})
    assert 'judge/worker.py:1:' in found.text and 'local_settings' not in found.text
    read = await box.call('read_file', {'repo': 'online-judge', 'path': 'judge/worker.py', 'ref': repos.first[:7]})
    assert '    2      return sub' in read.text
    blocked = await box.call('read_file', {'repo': 'online-judge', 'path': 'dmoj/local_settings.py'})
    assert blocked.is_error and 'secrets' in blocked.text
    bad = await box.call('read_file', {'repo': 'online-judge', 'path': 'x', 'ref': '--output=/tmp/x'})
    assert bad.is_error
    log = await box.call('git_log', {'repo': 'online-judge', 'between': f'{repos.first[:7]}..{repos.second[:7]}'})
    assert 'fix: retry judge' in log.text and 'add judge' not in log.text
    shown = await box.call('show_commit', {'repo': 'online-judge', 'ref': repos.first[:7]})
    assert 'judge/worker.py' in shown.text and 'SECRET_KEY' not in shown.text
    changes = await box.call('recent_changes', {'hours': 24})
    assert 'retry judge' in changes.text
    missing = await box.call('read_file', {'repo': 'nope', 'path': 'a'})
    assert missing.is_error and 'Available' in missing.text
