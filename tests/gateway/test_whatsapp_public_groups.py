import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest

from gateway.config import PlatformConfig
from plugins.platforms.whatsapp.adapter import WhatsAppAdapter


def _agent_adapter(groups=('123@g.us',), **extra):
    return WhatsAppAdapter(PlatformConfig(extra={
        'public_group_replies': True,
        'public_group_agent_access': True,
        'group_policy': 'allowlist',
        'group_allow_from': list(groups),
        **extra,
    }))


def test_public_group_slash_commands_must_address_bot():
    group, bot = '123@g.us', '999@s.whatsapp.net'
    adapter = _agent_adapter(require_mention=True)
    msg = {'chatId': group, 'isGroup': True, 'senderId': '888@s.whatsapp.net',
           'body': '/model gpt', 'messageId': 'm', 'botIds': [bot], 'mentionedIds': []}
    assert not adapter._should_process_message(msg)
    assert adapter._should_process_message(dict(msg, body='@999 /status', mentionedIds=[bot]))
    assert adapter._should_process_message(dict(msg, body='hai bjorn', mentionedIds=[bot]))
    assert not adapter._should_process_message(dict(msg, body='ordinary chat'))
    # Other groups keep upstream behavior.
    plain = WhatsAppAdapter(PlatformConfig(extra={'group_policy': 'allowlist', 'group_allow_from': [group],
                                                  'require_mention': True}))
    assert plain._should_process_message(msg)


def test_public_group_ids_need_replies_and_allowlist():
    adapter = _agent_adapter()
    assert adapter._public_group_ids() == {'123@g.us'}
    adapter._group_policy = 'open'
    assert not adapter._public_group_ids()
    adapter._group_policy = 'allowlist'
    adapter._public_group_replies = False
    assert not adapter.allows_public_group_agent_access('123@g.us')


def test_public_group_toolsets_default_is_safe():
    from gateway.public_group_policy import (
        FORBIDDEN_PUBLIC_GROUP_TOOLS, READONLY_SKILLS_TOOLSET, is_forbidden_public_group_tool,
        resolve_public_group_toolsets,
    )
    from tools.toolsets import resolve_toolset

    enabled = resolve_public_group_toolsets([])
    assert READONLY_SKILLS_TOOLSET in enabled and "skills" not in enabled
    tools = {t for name in enabled for t in resolve_toolset(name)}
    assert {"web_search", "skill_view", "skills_list"} <= tools
    assert not tools & FORBIDDEN_PUBLIC_GROUP_TOOLS
    assert not any(is_forbidden_public_group_tool(t) for t in tools)


def test_public_group_toolsets_drop_forbidden_and_unknown():
    from gateway.public_group_policy import resolve_public_group_toolsets

    enabled = resolve_public_group_toolsets([
        "web", "terminal", "file", "browser", "memory", "session_search",
        "cronjob", "code_execution", "hermes-whatsapp", "nope", "skills",
    ])
    assert enabled == ["skills_readonly", "web"]


def test_adapter_exposes_toolsets_only_for_full_access_groups():
    group, other = '123@g.us', '234@g.us'
    adapter = WhatsAppAdapter(PlatformConfig(extra={
        'public_group_replies': True,
        'public_group_agent_access': True,
        'group_policy': 'allowlist',
        'group_allow_from': [group],
        'public_group_toolsets': 'web, skills',
    }))
    assert adapter.public_group_toolsets(group) == ['skills', 'web']
    assert adapter.public_group_toolsets(other) is None


def test_adapter_toolsets_for_source_only_in_full_access_groups():
    from gateway.config import Platform

    adapter = _agent_adapter()

    def src(chat_type, chat_id='123@g.us'):
        return SimpleNamespace(platform=Platform.WHATSAPP, chat_type=chat_type, chat_id=chat_id)

    assert 'skills_readonly' in adapter.toolsets_for_source(src('group'))
    assert adapter.restricts_source(src('group'))
    assert adapter.toolsets_for_source(src('dm', chat_id='1@s.whatsapp.net')) is None
    assert adapter.toolsets_for_source(src('group', chat_id='999@g.us')) is None
    assert not adapter.restricts_source(src('dm', chat_id='1@s.whatsapp.net'))


def test_gateway_turn_toolsets_for_group_contain_no_forbidden_tool():
    """End to end through upstream's resolver: nothing it adds may reopen a forbidden tool."""
    from gateway.config import Platform
    from gateway.public_group_policy import is_forbidden_public_group_tool
    from gateway.run import GatewayRunner
    from tools.toolsets import resolve_toolset

    adapter = _agent_adapter(public_group_toolsets='web, skills, todo, clarify, delegation, terminal, browser')
    runner = SimpleNamespace(_delivery_adapter_for=lambda source: adapter)
    source = SimpleNamespace(platform=Platform.WHATSAPP, chat_type='group', chat_id='123@g.us')
    config = {'platform_toolsets': {'whatsapp': ['hermes-whatsapp']}}
    enabled = GatewayRunner._resolve_enabled_toolsets_for_source(runner, config, source, 'whatsapp')
    tools = {t for name in enabled for t in resolve_toolset(name)}
    assert 'web_search' in tools and 'skill_view' in tools
    assert not [t for t in tools if is_forbidden_public_group_tool(t)]
    dm = SimpleNamespace(platform=Platform.WHATSAPP, chat_type='dm', chat_id='1@s.whatsapp.net')
    dm_tools = {t for name in GatewayRunner._resolve_enabled_toolsets_for_source(runner, config, dm, 'whatsapp')
                for t in resolve_toolset(name)}
    assert 'terminal' in dm_tools


@pytest.mark.asyncio
async def test_public_group_media_limited_to_cache(tmp_path, monkeypatch):
    from gateway.platforms import base

    group, dm = '123@g.us', '1@s.whatsapp.net'
    cache = tmp_path / 'cache' / 'screenshots'
    cache.mkdir(parents=True)
    shot = cache / 'shot.png'
    shot.write_bytes(b'png')
    secret = tmp_path / 'memories' / 'USER.md'
    secret.parent.mkdir()
    secret.write_text('private')
    monkeypatch.setattr(base, 'MEDIA_DELIVERY_SAFE_ROOTS', (cache,))

    adapter = WhatsAppAdapter(PlatformConfig(extra={
        'public_group_replies': True,
        'public_group_agent_access': True,
        'group_policy': 'allowlist',
        'group_allow_from': [group],
    }))
    adapter._running = True
    adapter._http_session = object()
    adapter._check_managed_bridge_exit = AsyncMock(return_value=None)

    blocked = await adapter._send_media_to_bridge(group, str(secret), 'document')
    assert not blocked.success and 'not allowed' in blocked.error
    assert adapter._public_group_media_allowed(str(shot))
    assert not adapter._public_group_media_allowed(str(cache / '..' / '..' / 'memories' / 'USER.md'))
    # DMs keep the normal media path (fails later only because the fake session can't post).
    dm_result = await adapter._send_media_to_bridge(dm, str(secret), 'document')
    assert 'not allowed' not in (dm_result.error or '')


def test_public_group_toolsets_accept_plugin_toolset():
    from gateway.public_group_policy import resolve_public_group_toolsets
    from tools.toolsets import create_custom_toolset

    create_custom_toolset('xcamp_booking', 'test', tools=['xcamp_booking'])
    assert 'xcamp_booking' in resolve_public_group_toolsets(['web', 'xcamp_booking'])


def test_restricted_source_skips_memory_and_review():
    from gateway.config import Platform
    from gateway.public_group_policy import harden_restricted_agent, source_is_restricted

    adapter = _agent_adapter()
    runner = SimpleNamespace(_delivery_adapter_for=lambda source: adapter)
    group = SimpleNamespace(platform=Platform.WHATSAPP, chat_type='group', chat_id='123@g.us')
    dm = SimpleNamespace(platform=Platform.WHATSAPP, chat_type='dm', chat_id='1@s.whatsapp.net')
    assert source_is_restricted(runner, group)
    assert not source_is_restricted(runner, dm)

    def boom(source):
        raise RuntimeError
    assert source_is_restricted(SimpleNamespace(_delivery_adapter_for=boom), group)  # fails closed
    assert not source_is_restricted(SimpleNamespace(_delivery_adapter_for=boom), dm)
    agent = SimpleNamespace(_memory_nudge_interval=10, _skill_nudge_interval=10)
    harden_restricted_agent(agent)
    assert agent._memory_nudge_interval == agent._skill_nudge_interval == 0


def test_group_toolsets_are_a_strict_allowlist(monkeypatch):
    """Toolsets the resolver adds on its own (plugins, platform-native, MCP) never reach a group."""
    from gateway.config import Platform
    from gateway.run import GatewayRunner
    import tools.toolsets as ts

    real = ts._get_platform_tools
    monkeypatch.setattr(ts, '_get_platform_tools',
                        lambda cfg, plat, **kw: set(real(cfg, plat, **kw)) | {'mobile_device', 'terminal', 'my_mcp'})
    adapter = _agent_adapter(public_group_toolsets='web, skills')
    runner = SimpleNamespace(_delivery_adapter_for=lambda source: adapter)
    group = SimpleNamespace(platform=Platform.WHATSAPP, chat_type='group', chat_id='123@g.us')
    assert GatewayRunner._resolve_enabled_toolsets_for_source(runner, {}, group, 'whatsapp') == ['skills_readonly', 'web']
    dm = SimpleNamespace(platform=Platform.WHATSAPP, chat_type='dm', chat_id='1@s.whatsapp.net')
    assert 'mobile_device' in GatewayRunner._resolve_enabled_toolsets_for_source(runner, {}, dm, 'whatsapp')


def test_mobile_device_toolset_is_forbidden():
    from gateway.public_group_policy import is_forbidden_public_group_tool

    assert is_forbidden_public_group_tool('mobile_location')
    assert is_forbidden_public_group_tool('mobile_contacts_search')
