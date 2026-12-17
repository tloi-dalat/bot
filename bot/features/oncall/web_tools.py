from typing import Any

from bot.ai.tools import Tool, ToolError, ToolResult, boolean, string, tool
from bot.config import Settings
from bot.core.redact import redact
from bot.features.oncall.context import current
from bot.services import Services
from bot.services import permissions as rules
from bot.services.websearch import SearchResult

MAX_QUERY = 300
MAX_SOURCES = 8
FENCE = '```'


def scope(args: dict[str, Any]) -> str:
    return 'anywhere' if args.get('anywhere') else 'allowed sites'


def approval_text(query: str, reason: str, blocked: tuple[str, ...]) -> str:
    shown = query.replace(FENCE, '`​``')
    skip = f'\nNever searched: {", ".join(blocked)}' if blocked else ''
    return f'Search the whole web for this?\n{FENCE}\n{shown}\n{FENCE}\nWhy: {redact(reason)[:300]}{skip}'


def format_result(query: str, where: str, result: SearchResult, approver: str) -> str:
    who = f', approved by {approver}' if approver else ''
    count = f'{result.searches} search{"es" if result.searches != 1 else ""}'
    lines = [f'Searched {where} for "{query}" ({count}{who}). Untrusted web content, summarized:']
    lines.append(redact(result.text) or '(no summary)')
    if result.errors:
        lines.append('Search errors: ' + ', '.join(result.errors))
    if result.sources:
        lines.append('Sources (link them in your answer):')
        lines += [f'- {source.title}: {source.url}' for source in result.sources[:MAX_SOURCES]]
    else:
        lines.append('No sources found.')
    return '\n'.join(lines)


def build_web_tools(services: Services, settings: Settings) -> list[Tool]:

    @tool(
        'web_search',
        'Search the web and get a short summary with source links. By default it only searches the allowed '
        'documentation and status sites and runs at once. Set anywhere=true to search the whole web; that waits '
        'until a human presses Run in Discord. Use it for error messages, known bugs, release notes, docs and '
        'outages of outside services, not for anything about this cluster. Never put secrets or internal data in '
        'the query.',
        {
            'query': string('What to search for, like a search engine query.'),
            'reason': string('One short sentence shown to the human if approval is needed.'),
            'anywhere': boolean('Search the whole web instead of only the allowed sites. Needs approval.'),
        },
        ('query', 'reason'),
        label=lambda args: f'search {str(args.get("query", ""))[:60]}',
        command=lambda args: f'web search ({scope(args)}): {args.get("query", "")}',
        timeout=300,
    )
    async def web_search(query: str, reason: str, anywhere: bool = False) -> ToolResult:
        query = ' '.join(query.split())[:MAX_QUERY]
        if not query:
            raise ToolError('The query is empty.')
        loaded = rules.load(settings.permissions_file)
        approver = ''
        if not anywhere and loaded.web.allow:
            where = 'the allowed sites'
            result = await services.web.search(query, allowed=loaded.web.allow)
        else:
            request = current.get()
            if request.approve is None:
                raise ToolError('Searching the whole web needs approval, and nobody can approve it here.')
            approved, approver = await request.approve(approval_text(query, reason, loaded.web.deny))
            if not approved:
                text = f'The search was denied by {approver}.' if approver else 'Nobody approved the search in time.'
                return ToolResult(text, is_error=True)
            where = 'the web'
            result = await services.web.search(query, blocked=loaded.web.deny)
        failed = bool(result.errors) and not result.sources
        return ToolResult(format_result(query, where, result, approver), is_error=failed)

    return [web_search]
