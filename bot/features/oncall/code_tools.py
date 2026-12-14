from bot.ai.tools import Tool, ToolError, boolean, integer, string, tool
from bot.config import Settings
from bot.core.redact import redact
from bot.insights.changes import format_changes, recent_changes
from bot.services import Services
from bot.services.repos import check_ref, is_secret_path, secret_pathspecs

MAX_FILE_LINES = 400
MAX_GREP_MATCHES = 60
MAX_SHOW_LINES = 300
REF_HELP = (
    'Git ref: a branch, tag or commit. Image tags map to code: main-<sha> is commit <sha>, '
    'X.Y.Z is the tag X.Y.Z. Leave empty for the default branch.'
)


def _check_path(path: str) -> str:
    path = path.strip().lstrip('/')
    if not path or '..' in path.split('/') or path.startswith('-'):
        raise ToolError(f'Invalid path: {path}')
    if is_secret_path(path):
        raise ToolError(f'{path} may hold secrets and cannot be read.')
    return path


def build_code_tools(services: Services, settings: Settings) -> list[Tool]:
    repos = services.repos

    @tool(
        'list_repos',
        'List the GitHub repositories whose code you can read.',
        label=lambda _: 'repos',
        command=lambda _: 'gh repo list',
    )
    async def list_repos() -> str:
        if not repos.enabled:
            raise ToolError('Code access is not configured (no GitHub App).')
        rows = [f'{repo.name} (default branch {repo.default_branch}{"" if repo.ready else ", cloning"})'
                for repo in sorted(repos.repos.values(), key=lambda r: r.name)]
        return '\n'.join(rows) or 'No repositories yet; they are still being cloned.'

    @tool(
        'search_code',
        f"Search a repo's default branch with a regular expression (git grep). Returns at most {MAX_GREP_MATCHES} "
        'matching lines with file and line number.',
        {
            'repo': string('Repository name.'),
            'pattern': string('Extended regular expression, e.g. "def judge_submission" or "SESSION_.*TIMEOUT".'),
            'path': string('Optional path or glob to limit the search, e.g. "judge/" or "*.py".'),
            'ignore_case': boolean('Case-insensitive search.'),
        },
        ('repo', 'pattern'),
        label=lambda args: f'grep {args["repo"]}',
        command=lambda args: f'git -C {args["repo"]} grep -nE {args["pattern"]!r}' + (
            f' -- {args["path"]}' if args.get('path') else ''),
    )
    async def search_code(repo: str, pattern: str, path: str | None = None, ignore_case: bool = False) -> str:
        args = ['grep', '-n', '-I', '-E', '--max-count=20']
        if ignore_case:
            args.append('-i')
        args += ['-e', pattern, '--', path.strip().lstrip('/') if path else '.', *secret_pathspecs()]
        out = await repos.git(repo, *args, allow_fail=True)
        lines = out.splitlines()
        if not lines:
            return 'No matches.'
        shown = [line if len(line) <= 300 else line[:299] + '…' for line in lines[:MAX_GREP_MATCHES]]
        extra = f'\n… {len(lines) - MAX_GREP_MATCHES} more matches; narrow the pattern or path.' if len(
            lines) > MAX_GREP_MATCHES else ''
        return redact('\n'.join(shown)) + extra

    @tool(
        'read_file',
        f'Read a file from a repo at a ref, with line numbers (at most {MAX_FILE_LINES} lines per call).',
        {
            'repo': string('Repository name.'),
            'path': string('File path in the repo.'),
            'ref': string(REF_HELP),
            'start_line': integer('First line to show.', 1),
            'end_line': integer('Last line to show.', 1),
        },
        ('repo', 'path'),
        label=lambda args: f'read {args["repo"]}/{args["path"]}',
        command=lambda args: f'git -C {args["repo"]} show {args.get("ref") or "HEAD"}:{args["path"]}',
    )
    async def read_file(
        repo: str, path: str, ref: str | None = None, start_line: int = 1, end_line: int | None = None,
    ) -> str:
        path = _check_path(path)
        target = check_ref(ref) if ref else 'HEAD'
        content = await repos.git(repo, 'show', f'{target}:{path}')
        lines = content.splitlines()
        start = max(1, start_line)
        end = min(len(lines), end_line or start + MAX_FILE_LINES - 1, start + MAX_FILE_LINES - 1)
        body = '\n'.join(f'{number:>5}  {lines[number - 1]}' for number in range(start, end + 1))
        more = f'\n… file has {len(lines)} lines; read more with start_line={end + 1}.' if end < len(lines) else ''
        return redact(f'{repo}/{path} at {target}, lines {start}-{end}:\n{body}{more}')

    @tool(
        'git_log',
        'Recent commits of a repo, optionally only those touching a path or between two refs.',
        {
            'repo': string('Repository name.'),
            'path': string('Only commits touching this path.'),
            'between': string('Commit range like "0.10.0..0.11.0" or "abc1234..def5678".'),
            'since_days': integer('Only commits from the last N days.', 1, 365),
            'limit': integer('How many commits.', 1, 50),
        },
        ('repo',),
        label=lambda args: f'git log {args["repo"]}',
        command=lambda args: f'git -C {args["repo"]} log --oneline' + (
            f' {args["between"]}' if args.get('between') else '') + (f' -- {args["path"]}' if args.get('path') else ''),
    )
    async def git_log(
        repo: str, path: str | None = None, between: str | None = None, since_days: int | None = None, limit: int = 20,
    ) -> str:
        args = ['log', f'--max-count={max(1, min(limit, 50))}', '--date=short', '--format=%h %ad %an: %s']
        if since_days:
            args.append(f'--since={since_days}.days')
        if between:
            parts = between.split('..')
            if len(parts) != 2:
                raise ToolError('range must look like A..B.')
            args.append('..'.join(check_ref(part) for part in parts))
        else:
            args.append(f'origin/{repos.get(repo).default_branch}')
        if path:
            args += ['--', path.strip().lstrip('/')]
        out = await repos.git(repo, *args)
        return out.strip() or 'No commits.'

    @tool(
        'show_commit',
        f'Show one commit: message, changed files and the diff (at most {MAX_SHOW_LINES} lines).',
        {
            'repo': string('Repository name.'),
            'ref': string('Commit sha or tag.'),
            'stat_only': boolean('Only the message and changed files, no diff.'),
        },
        ('repo', 'ref'),
        label=lambda args: f'commit {args["repo"]}@{args["ref"][:8]}',
        command=lambda args: f'git -C {args["repo"]} show {"--stat " if args.get("stat_only") else ""}{args["ref"]}',
    )
    async def show_commit(repo: str, ref: str, stat_only: bool = False) -> str:
        args = ['show', '--stat', '--format=%H%n%an, %ad%n%n%B', check_ref(ref)]
        if not stat_only:
            args.insert(2, '--patch')
        out = await repos.git(repo, *args, '--', '.', *secret_pathspecs())
        lines = out.splitlines()
        extra = f'\n… {len(lines) - MAX_SHOW_LINES} more lines cut.' if len(lines) > MAX_SHOW_LINES else ''
        return redact('\n'.join(lines[:MAX_SHOW_LINES])) + extra

    @tool(
        'recent_changes',
        'What was deployed to this cluster recently: Argo CD deploys with the control-plane commit behind each, '
        'image tag changes and the app commits each new image includes. Check this early when something broke.',
        {
            'hours': integer('How far back to look.', 1, 336),
            'app': string('Only Argo CD apps whose name contains this, e.g. "online-judge".'),
        },
        label=lambda args: f'changes {args.get("hours", 24)}h',
        command=lambda args: f'argocd app history + git log control-plane  # last {args.get("hours", 24)}h',
    )
    async def changes(hours: int = 24, app: str | None = None) -> str:
        revisions = await recent_changes(
            services.kube, repos, settings.argocd_namespace, settings.control_plane_repo, hours, app,
        )
        return format_changes(revisions, hours)

    return [list_repos, search_code, read_file, git_log, show_commit, changes]
