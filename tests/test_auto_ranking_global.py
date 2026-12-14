"""Focused tests for global cross-group mode in auto ranking push."""
from __future__ import annotations

import asyncio
import json
from datetime import date

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models import Group, Message, MessageLog
from app.models_auto_ranking import AutoRankingConfig
from app.services import auto_ranking_push


def _test_session_factory():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(
        engine,
        tables=[Group.__table__, Message.__table__, MessageLog.__table__],
    )
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def _make_config(rank_metric: str = 'global_ranking', global_title: str = '') -> AutoRankingConfig:
    return AutoRankingConfig(
        id=1,
        name='水钢跨群总排行',
        enabled=1,
        crm_group_ids_json='[101, 102]',
        target_local_group_id=10,
        must_scene_keys_json='["top_leader"]',
        extra_scene_pool_json='[]',
        scene_count=3,
        speech_style='competitive',
        include_breakdown_on_monday=1,
        skip_weekends=0,
        skip_dates_json='[]',
        push_hour=0,
        push_minute=0,
        rank_metric=rank_metric,
        global_title=global_title,
    )


def test_global_mode_builds_single_merged_item(monkeypatch):
    calls = {}

    def _fake_overview(*, crm_group_ids, crm_group_names, top_n, speech_style, title=None):
        calls['overview'] = (crm_group_ids, crm_group_names, top_n, speech_style, title)
        return {
            'msg_type': 'markdown',
            'content_json': {'content': '水钢减重 — 跨群总排行\n个人 TOP10 + 社群 PK'},
            'group_count': 2,
            'member_count': 95,
        }

    def _unexpected_preview(**kwargs):
        raise AssertionError('global_ranking should not call preview_ranking_batch')

    monkeypatch.setattr(auto_ranking_push, 'fetch_crm_group_names', lambda ids: {101: '一群', 102: '二群'})
    monkeypatch.setattr(auto_ranking_push, 'generate_global_overview', _fake_overview)
    monkeypatch.setattr(auto_ranking_push, 'preview_ranking_batch', _unexpected_preview)

    items, error = auto_ranking_push._generate_ranking_items(
        _make_config(global_title='水钢减重 — 跨群总排行'), [101, 102], date(2026, 12, 15)
    )

    assert error == ''
    assert calls['overview'] == ([101, 102], {101: '一群', 102: '二群'}, 10, 'competitive', '水钢减重 — 跨群总排行')
    assert len(items) == 1
    assert items[0]['skipped'] is False
    assert '水钢减重 — 跨群总排行' in items[0]['content_json']['content']


def test_global_mode_returns_error_when_no_positive_points(monkeypatch):
    monkeypatch.setattr(auto_ranking_push, 'fetch_crm_group_names', lambda ids: {})
    monkeypatch.setattr(auto_ranking_push, 'generate_global_overview', lambda **kwargs: None)

    items, error = auto_ranking_push._generate_ranking_items(_make_config(), [101, 102], date(2026, 12, 15))

    assert items == []
    assert error == '无有效跨群积分数据'


def test_per_group_mode_still_uses_preview_batch(monkeypatch):
    monkeypatch.setattr(auto_ranking_push, 'fetch_crm_group_names', lambda ids: {101: '一群'})
    monkeypatch.setattr(
        auto_ranking_push,
        'preview_ranking_batch',
        lambda **kwargs: {'items': [{'crm_group_id': 101, 'skipped': False, 'content_json': {'content': '单群榜'}}]},
    )

    items, error = auto_ranking_push._generate_ranking_items(_make_config('current_points'), [101], date(2026, 12, 15))

    assert error == ''
    assert len(items) == 1
    assert items[0]['content_json']['content'] == '单群榜'


def test_execute_auto_ranking_global_mode_sends_merged_message(monkeypatch):
    SessionLocal = _test_session_factory()
    db = SessionLocal()
    db.add(Group(id=10, name='运营汇总群', webhook_cipher='encrypted', enabled=1))
    db.commit()
    db.close()

    sent_payloads = []

    async def _fake_send(*, webhook, msg_type, content, group_key):
        sent_payloads.append((webhook, msg_type, content, group_key))
        return {'msgtype': msg_type}, {'errcode': 0, 'errmsg': 'ok'}

    monkeypatch.setattr(auto_ranking_push, 'SessionLocal', SessionLocal)
    monkeypatch.setattr(auto_ranking_push, 'fetch_crm_group_names', lambda ids: {101: '一群', 102: '二群'})
    monkeypatch.setattr(auto_ranking_push, 'resolve_group_webhook', lambda group: 'https://qyapi.weixin.qq.com/test')
    monkeypatch.setattr(
        auto_ranking_push, 'generate_global_overview',
        lambda **kwargs: {
            'msg_type': 'markdown',
            'content_json': {'content': '🏆 跨群总排行\n🥇 张三（一群）300分'},
        },
    )
    monkeypatch.setattr(auto_ranking_push.WeComService, 'send', staticmethod(_fake_send))

    cfg = _make_config()
    result = asyncio.run(auto_ranking_push.execute_auto_ranking(cfg))

    assert result == {'sent': 1, 'skipped': 0, 'failed': 0, 'error': ''}
    assert len(sent_payloads) == 2  # 1 条跨群排行 + 1 条完成通知
    assert '张三' in sent_payloads[0][2]['content']
    assert sent_payloads[1][1] == 'markdown'

    db = SessionLocal()
    try:
        messages = db.query(Message).filter(Message.source_type == 'auto_ranking').all()
        assert len(messages) == 1
        assert messages[0].status == 'sent'
        assert json.loads(messages[0].rendered_content)['content'].startswith('🏆 跨群总排行')
    finally:
        db.close()


def test_global_overview_title_custom_and_default(monkeypatch):
    from app.services import crm_global_ranking

    members = [
        {'id': 1, 'name': '张三', 'current_points': 120.0, 'week_points': 20.0, 'month_points': 50.0},
        {'id': 2, 'name': '李四', 'current_points': 80.0, 'week_points': 10.0, 'month_points': 30.0},
    ]
    monkeypatch.setattr(crm_global_ranking, 'crm_group_enabled', lambda: True)
    monkeypatch.setattr(
        crm_global_ranking,
        'fetch_crm_group_members_bulk',
        lambda ids: {101: {'group_name': '一群', 'members': members}},
    )

    custom = crm_global_ranking.generate_global_overview([101], {101: '一群'}, title='  水钢减重项目 — 跨群总排行 ')
    assert custom is not None
    assert custom['title'] == '水钢减重项目 — 跨群总排行'
    assert custom['content_json']['content'].splitlines()[0] == '水钢减重项目 — 跨群总排行'

    fallback = crm_global_ranking.generate_global_overview([101], {101: '一群'}, title='   ')
    assert fallback is not None
    assert fallback['title'] == crm_global_ranking.DEFAULT_GLOBAL_RANKING_TITLE


def test_schema_migration_adds_global_title_column():
    from sqlalchemy import inspect

    from app.schema_migrations import ensure_auto_ranking_config_schema

    engine = create_engine("sqlite://", future=True)
    ensure_auto_ranking_config_schema(engine)
    cols = {c["name"] for c in inspect(engine).get_columns("auto_ranking_configs")}
    assert "global_title" in cols
    assert "rank_metric" in cols
