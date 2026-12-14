import re

_PEM = re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----', re.DOTALL)
_URL_CREDENTIALS = re.compile(r'(?P<scheme>[a-z][a-z0-9+.-]*://)[^\s:/@]+:[^\s@/]+@', re.IGNORECASE)
_AUTH_HEADER = re.compile(
    r'(?P<key>authorization|proxy-authorization)(?P<sep>["\']?\s*[:=]\s*["\']?)'
    r'(?:bearer|basic|token)?\s*[^\s"\',;]+',
    re.IGNORECASE,
)
_KEY_VALUE = re.compile(
    r'(?P<key>[\w.-]*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|private[_-]?key'
    r'|credential|cookie|sessionid)[\w.-]*)'
    r'(?P<sep>["\']?\s*[:=]\s*["\']?)'
    r'(?P<value>[^\s"\',;&]+)',
    re.IGNORECASE,
)
_BEARER = re.compile(r'\bbearer\s+[A-Za-z0-9._~+/=-]{8,}', re.IGNORECASE)
_JWT = re.compile(r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b')
_KNOWN_TOKENS = re.compile(
    r'\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}'
    r'|xox[abpr]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|[MNO][A-Za-z\d_-]{23,}\.[\w-]{6}\.[\w-]{27,})\b',
)
_EMAIL = re.compile(r'\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b')

MASK = '[REDACTED]'


def redact(text: str) -> str:
    text = _PEM.sub(MASK, text)
    text = _URL_CREDENTIALS.sub(lambda m: f'{m.group("scheme")}{MASK}@', text)
    text = _AUTH_HEADER.sub(lambda m: f'{m.group("key")}{m.group("sep")}{MASK}', text)
    text = _KEY_VALUE.sub(lambda m: f'{m.group("key")}{m.group("sep")}{MASK}', text)
    text = _BEARER.sub(f'Bearer {MASK}', text)
    text = _JWT.sub(MASK, text)
    text = _KNOWN_TOKENS.sub(MASK, text)
    return _EMAIL.sub('[EMAIL]', text)
