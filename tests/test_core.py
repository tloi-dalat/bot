import io
from types import SimpleNamespace

from PIL import Image

from bot.core.access import Policy
from bot.core.attachments import shrink_image
from bot.core.conversation import _merge, embed_text, strip_footer
from bot.core.parts import TextPart, Turn
from bot.core.redact import redact
from bot.core.reply import MESSAGE_LIMIT, Reply, render, split_text


def test_redact_secrets():
    text = '\n'.join([
        'connecting to redis://default:hunter2@redis:6379/2',
        'DB_PASSWORD=supersecret user=judge',
        '"api_key": "abc123"',
        'Authorization: Bearer abcdefghijklmnop',
        'token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N',
        'key sk-ant-api03-abcdefghijklmnopqrstuv',
        'mail from someone@example.com',
        '-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----',
        'GET /api/v2/problems 200 12ms',
    ])
    out = redact(text)
    for secret in ('hunter2', 'supersecret', 'abc123', 'abcdefghijklmnop', 'eyJhbGci', 'sk-ant', 'someone@', 'MIIE'):
        assert secret not in out
    assert 'user=judge' in out
    assert 'GET /api/v2/problems 200 12ms' in out
    assert '[EMAIL]' in out


def test_policy():
    policy = Policy(channel_ids=frozenset({1}), role_ids=frozenset({10}), user_ids=frozenset({100}))
    member = SimpleNamespace(id=5, roles=[SimpleNamespace(id=10)])
    stranger = SimpleNamespace(id=6, roles=[SimpleNamespace(id=11)])
    owner = SimpleNamespace(id=100, roles=[])
    channel = SimpleNamespace(id=1)
    thread = SimpleNamespace(id=2, parent_id=1)
    other = SimpleNamespace(id=3)
    guild = object()
    assert policy.allows(SimpleNamespace(guild=guild, channel=channel, author=member))
    assert not policy.allows(SimpleNamespace(guild=guild, channel=thread, author=owner))
    assert not policy.allows(SimpleNamespace(guild=guild, channel=channel, author=stranger))
    assert not policy.allows(SimpleNamespace(guild=guild, channel=other, author=owner))
    assert not policy.allows(SimpleNamespace(guild=None, channel=channel, author=owner))


def test_split_text_keeps_limit_and_code_blocks():
    text = 'intro\n```\n' + '\n'.join(f'line {i} ' + 'x' * 60 for i in range(80)) + '\n```\nend'
    chunks = split_text(text)
    assert len(chunks) > 1
    assert all(len(chunk) <= MESSAGE_LIMIT for chunk in chunks)
    assert all(chunk.count('```') % 2 == 0 for chunk in chunks)


def test_render_footer_and_overflow():
    chunks, artifacts = render(Reply('short answer', footer='checked: pods online-judge'))
    assert chunks == ['short answer\n-# checked: pods online-judge']
    assert artifacts == []
    chunks, artifacts = render(Reply('word ' * 3000, footer='checked: x'))
    assert len(chunks) == 1
    assert artifacts[0].filename == 'answer.md'
    assert chunks[0].endswith('-# checked: x')


def test_strip_footer_and_merge():
    assert strip_footer('answer\n-# checked: nodes') == 'answer'
    turns = _merge([
        Turn('assistant', [TextPart('a')]),
        Turn('user', [TextPart('b')]),
        Turn('user', [TextPart('c')]),
        Turn('user', []),
    ])
    assert [turn.role for turn in turns] == ['user', 'assistant', 'user']
    assert [part.text for part in turns[2].parts] == ['b', 'c']


def test_embed_text():
    embed = SimpleNamespace(
        title='[FIRING] CeleryStuck', description='queue growing',
        fields=[SimpleNamespace(name='namespace', value='online-judge')], footer=SimpleNamespace(text='prod'),
    )
    assert embed_text(embed) == '[FIRING] CeleryStuck\nqueue growing\nnamespace: online-judge\nprod'


def test_shrink_image():
    buffer = io.BytesIO()
    Image.new('RGB', (4000, 2000), 'white').save(buffer, format='PNG')
    data, media_type = shrink_image(buffer.getvalue(), 'image/png', 1568)
    with Image.open(io.BytesIO(data)) as image:
        assert max(image.size) == 1568
    assert media_type == 'image/jpeg'
    small = io.BytesIO()
    Image.new('RGB', (100, 50)).save(small, format='PNG')
    assert shrink_image(small.getvalue(), 'image/png', 1568) == (small.getvalue(), 'image/png')
