import asyncio
import importlib
import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / 'plugins' / 'astrbot_plugin_pc_hospital'
if 'astrbot' not in sys.modules:
    astrbot = types.ModuleType('astrbot')
    api = types.ModuleType('astrbot.api')
    api.logger = types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
    sys.modules['astrbot'] = astrbot
    sys.modules['astrbot.api'] = api
if 'aiohttp' not in sys.modules:
    aiohttp = types.ModuleType('aiohttp')
    aiohttp.ClientTimeout = lambda *a, **k: None
    aiohttp.ClientSession = type('ClientSession', (), {})
    sys.modules['aiohttp'] = aiohttp
if 'hospital_service_test_pkg' not in sys.modules:
    pkg = types.ModuleType('hospital_service_test_pkg')
    pkg.__path__ = [str(ROOT)]
    sys.modules[pkg.__name__] = pkg

service_core = importlib.import_module('hospital_service_test_pkg.service_core')
service_mod = importlib.import_module('hospital_service_test_pkg.service')
HospitalService = service_mod.HospitalService


class FakeEvent:
    def __init__(self, sender='u1'):
        self.unified_msg_origin = 'default_1:GroupMessage:abc'
        self.extra = {}
        self.sender = sender

    def get_extra(self, key, default=None):
        return self.extra.get(key, default)

    def set_extra(self, key, value):
        self.extra[key] = value

    def get_sender_id(self):
        return self.sender


class FakePlugin:
    def __init__(self, state_path, **config):
        self.config = {'service_enabled': True, 'service_state_path': str(state_path), **config}
        self.context = types.SimpleNamespace(get_registered_star=lambda *a, **k: None)


class ServiceRuntimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state_path = Path(self.tmp.name) / 'state.json'
        self.service = HospitalService(FakePlugin(self.state_path))

    def arun(self, coro):
        return asyncio.run(coro)

    def test_classify_intent_ai_for_unmatched_message_and_fallback(self):
        missing = HospitalService(FakePlugin(
            self.state_path,
            service_intent_enabled=True,
            service_intent_private_config_path=str(Path(self.tmp.name) / 'missing.json'),
        ))
        self.assertEqual(self.arun(missing.classify_intent('可以来清灰吗')),
                         {'service': True, 'shop': False})
        self.assertEqual(self.arun(missing.classify_intent('电脑蓝屏了怎么办')),
                         {'service': False, 'shop': False})
        self.assertEqual(self.arun(missing.classify_intent('换热点也不行')),
                         {'service': False, 'shop': False})
        self.assertEqual(self.arun(missing.classify_intent('东湖校区那边今天能送过去修吗')),
                         {'service': True, 'shop': False})
        self.assertGreater(missing._intent_fail_until, 0)

        service = HospitalService(FakePlugin(self.state_path, service_intent_enabled=True))
        calls = []

        async def fake_ai(text):
            calls.append(text)
            return {'service': True, 'shop': False}

        service._ai_intent = fake_ai
        self.assertEqual(self.arun(service.classify_intent('东湖校区那边今天能送过去修吗')),
                         {'service': True, 'shop': False})
        self.assertEqual(self.arun(service.classify_intent('佬们，A区的电脑医院还待客吗？')),
                         {'service': True, 'shop': False})
        self.assertEqual(calls, ['东湖校区那边今天能送过去修吗', '佬们，A区的电脑医院还待客吗？'])

        async def misses(text):
            return {'service': False, 'shop': False}

        service._ai_intent = misses
        self.assertEqual(self.arun(service.classify_intent('可以来清灰吗')),
                         {'service': True, 'shop': False})
        self.assertEqual(self.arun(service.classify_intent('电脑蓝屏了怎么办')),
                         {'service': False, 'shop': False})

        fail = HospitalService(FakePlugin(self.state_path, service_intent_enabled=True))
        attempts = []

        async def down(text):
            attempts.append(text)
            raise ValueError('gateway down')

        fail._ai_intent = down
        self.assertEqual(self.arun(fail.classify_intent('佬们，A区的电脑医院还待客吗？')),
                         {'service': True, 'shop': False})
        self.assertEqual(self.arun(fail.classify_intent('换热点也不行')),
                         {'service': False, 'shop': False})
        self.assertEqual(attempts, ['佬们，A区的电脑医院还待客吗？'], '失败后退避期内不再调用分类器')

        disabled = HospitalService(FakePlugin(
            self.state_path,
            service_intent_enabled=False,
        ))
        self.assertEqual(self.arun(disabled.classify_intent('换热点也不行')),
                         {'service': False, 'shop': False})

    def test_ai_intent_http_response_errors_and_payload(self):
        creds = Path(self.tmp.name) / 'credentials.json'
        creds.write_text(json.dumps({'base_url': 'https://gateway.test/v1', 'api_key': 'test-key'}),
                         encoding='utf-8')
        service = HospitalService(FakePlugin(
            self.state_path,
            service_intent_enabled=True,
            service_intent_private_config_path=str(creds),
        ))

        class FakeContent:
            def __init__(self, payload):
                self.payload = payload

            async def read(self, _limit):
                return self.payload

        class FakeResponse:
            def __init__(self, status, payload):
                self.status = status
                self.content = FakeContent(payload)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

        class FakeSession:
            def __init__(self, response):
                self.response = response

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def post(self, *args, **kwargs):
                self.last_payload = kwargs.get('json')
                return self.response

        response = FakeResponse(200, b'{"choices":[{"message":{"content":"{\\"service\\":true,\\"shop\\":false}"}}]}')
        session = FakeSession(response)
        with patch.object(service_mod.aiohttp, 'ClientSession', lambda *a, **k: session):
            result = self.arun(service._ai_intent('东湖校区今天能送过去修吗'))
        self.assertEqual(result, {'service': True, 'shop': False})
        self.assertEqual(session.last_payload['model'], service_core.DEFAULT_INTENT_MODEL)

        for status, payload in [
            (503, b'{}'),
            (200, b'{"choices":[]}'),
            (200, b'{"choices":[{"message":{"content":"not-json"}}]}'),
            (200, b'x' * 65537),
        ]:
            session = FakeSession(FakeResponse(status, payload))
            with patch.object(service_mod.aiohttp, 'ClientSession', lambda *a, **k: session):
                with self.assertRaises(ValueError):
                    self.arun(service._ai_intent('测试'))

        with patch.object(service_mod.aiohttp, 'ClientSession', side_effect=asyncio.TimeoutError()):
            self.assertEqual(self.arun(service.classify_intent('今天天气不错')),
                             {'service': False, 'shop': False})

    def test_intent_config_defaults_in_templates_and_schema(self):
        root = Path(__file__).resolve().parents[1]
        templates = json.loads((root / 'config/templates.json').read_text(encoding='utf-8-sig'))
        plugins = templates['plugins']
        self.assertEqual(plugins['astrbot_plugin_pc_hospital']['service_intent_model'],
                         service_core.DEFAULT_INTENT_MODEL)
        self.assertTrue(plugins['astrbot_plugin_pc_hospital']['service_intent_enabled'])
        self.assertEqual(plugins['astrbot_plugin_hospital_proactive']['model'],
                         service_core.DEFAULT_INTENT_MODEL)
        schema = json.loads((root / 'plugins/astrbot_plugin_pc_hospital/_conf_schema.json').read_text(encoding='utf-8-sig'))
        self.assertEqual(schema['service_intent_model']['default'], service_core.DEFAULT_INTENT_MODEL)
        proactive_schema = json.loads(
            (root / 'plugins/astrbot_plugin_hospital_proactive/_conf_schema.json').read_text(encoding='utf-8-sig')
        )
        self.assertEqual(proactive_schema['model']['default'], service_core.DEFAULT_INTENT_MODEL)

    def test_build_reply_buttons_and_doc_links_and_dedupe(self):
        event = FakeEvent()
        event.set_extra('_hospital_repair_request', True)
        event.set_extra('_hospital_service_context', {
            'next': {'kind': 'available', 'url': 'https://pczafu.cn/repair-activities/00000000-0000-4000-8000-000000000001'},
            'calendar': {'startDate': '2026-09-01', 'source': 'CONFIGURED', 'recording': True},
        })
        event.set_extra('_hospital_doc_hits', [{
            'source': 'DOC__src__Manual__ThirdPartyRepair.md',
            'title': '学校周边第三方维修点',
            'url': 'https://pczafu.cn/handbook/Manual/ThirdPartyRepair.html',
            'content': '',
        }])
        composed = self.arun(self.service.build_reply(event, '可以先看《学校周边第三方维修点》的建议。'))
        self.assertIn('《学校周边第三方维修点》 https://pczafu.cn/handbook/Manual/ThirdPartyRepair.html', composed['body'])
        self.assertEqual(composed['buttons'], {
            'activity_url': 'https://pczafu.cn/repair-activities/00000000-0000-4000-8000-000000000001',
            'docs_url': 'https://pczafu.cn/handbook/',
        })
        text = self.service.finalize_text(composed, proactive=True)
        self.assertTrue(text.endswith(service_mod.PROACTIVE_HINT))
        self.assertIn('AI 建议仅供参考。', text)
        # Same user within an hour gets no duplicate buttons.
        second = FakeEvent()
        second.set_extra('_hospital_repair_request', True)
        second.set_extra('_hospital_service_context', event.get_extra('_hospital_service_context'))
        composed2 = self.arun(self.service.build_reply(second, '再来一次'))
        self.assertIsNone(composed2['buttons'])
        # Fallback text includes links when button sending fails.
        fallback = self.service.finalize_text(composed, fallback=True)
        self.assertIn('预约活动：https://pczafu.cn/repair-activities/00000000-0000-4000-8000-000000000001', fallback)
        self.assertIn('电医文档：https://pczafu.cn/handbook/', fallback)

    def test_no_activity_records_distinct_users_and_holiday_does_not(self):
        def event(sender='u1'):
            e = FakeEvent(sender)
            e.set_extra('_hospital_repair_request', True)
            return e

        # Use controlled context directly instead of live network.
        ctx_recording = {'next': {'kind': 'none'}, 'calendar': {'startDate': '2026-09-01', 'source': 'CONFIGURED', 'recording': True}}
        ctx_holiday = {'next': {'kind': 'none'}, 'calendar': {'startDate': '2026-09-01', 'source': 'CONFIGURED', 'recording': False}}
        # Reset state baseline after real evaluate may have initialized it from network.
        self.service.state.seen_activity_ids = set()
        self.service.state.baseline_initialized = True
        e1 = event('u1')
        e1.set_extra('_hospital_service_context', ctx_recording)
        c1 = self.arun(self.service.build_reply(e1, '暂不确定'))
        self.assertIn(service_core.NO_ACTIVITY_RECORDED_NOTICE, c1['body'])
        self.assertEqual(self.service.state.demand_count, 1)
        e2 = event('u1')
        e2.set_extra('_hospital_service_context', ctx_recording)
        self.arun(self.service.build_reply(e2, '再问一次'))
        self.assertEqual(self.service.state.demand_count, 1)
        e3 = event('u2')
        e3.set_extra('_hospital_service_context', ctx_recording)
        self.arun(self.service.build_reply(e3, '我也问'))
        self.assertEqual(self.service.state.demand_count, 2)
        e4 = event('u3')
        e4.set_extra('_hospital_service_context', ctx_holiday)
        c4 = self.arun(self.service.build_reply(e4, '寒假还开吗'))
        self.assertIn(service_core.HOLIDAY_TEXT, c4['body'])
        self.assertEqual(self.service.state.demand_count, 2)

    def test_tick_daily_report_and_reminder(self):
        sent = []
        targets = ['default:GroupMessage:' + 'A' * 32, 'default:GroupMessage:' + 'B' * 32]
        self.service.management_sessions = lambda: list(targets)

        async def fake_send(body, pending):
            sent.append((body, list(pending)))
            return list(pending)

        self.service._send_management = fake_send
        state = self.service.state
        state.baseline_initialized = True
        state.demand_users = {'u1', 'u2'}

        async def fake_eval(now=None):
            return {
                'next': {'kind': 'none'},
                'calendar': {'startDate': '2026-09-01', 'source': 'FALLBACK', 'recording': True},
            }

        self.service.evaluate = fake_eval
        # 21:00 Asia/Shanghai = 13:00 UTC on Oct 15 (recording true)
        self.arun(self.service.tick(datetime(2026, 10, 15, 13, tzinfo=timezone.utc)))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], '当前累计待安排维修需求：2 人')
        self.assertEqual(sent[0][1], targets)
        self.arun(self.service.tick(datetime(2026, 10, 15, 13, 5, tzinfo=timezone.utc)))
        self.assertEqual(len(sent), 1)

        sent.clear()
        async def fallback_aug(now=None):
            return {'next': {'kind': 'none'}, 'calendar': {'startDate': '2026-09-01', 'source': 'FALLBACK', 'recording': False}}

        self.service.evaluate = fallback_aug
        # Aug 26 09:00 Shanghai = 01:00 UTC -> in Aug25-31 reminder window; no demand report during holiday.
        self.arun(self.service.tick(datetime(2026, 8, 26, 1, tzinfo=timezone.utc)))
        self.assertEqual(len(sent), 1)
        self.assertIn('开学时间提醒', sent[0][0])
        self.assertIn('https://pczafu.cn/admin/settings', sent[0][0])
        # Configured start stops reminder.
        sent.clear()

        async def configured(now=None):
            return {'next': {'kind': 'none'}, 'calendar': {'startDate': '2026-09-01', 'source': 'CONFIGURED', 'recording': False}}

        self.service.evaluate = configured
        self.arun(self.service.tick(datetime(2026, 8, 26, 1, tzinfo=timezone.utc)))
        self.assertEqual(sent, [])

    def test_tick_retries_failed_or_partial_management_delivery(self):
        targets = ['default:GroupMessage:' + 'C' * 32, 'default:GroupMessage:' + 'D' * 32]
        self.service.management_sessions = lambda: list(targets)
        calls = []

        async def partial(body, pending):
            calls.append(list(pending))
            return pending[:1]

        self.service._send_management = partial
        state = self.service.state
        state.baseline_initialized = True
        state.demand_users = {'u1'}

        async def recording(now=None):
            return {'next': {'kind': 'none'},
                    'calendar': {'startDate': '2026-09-01', 'source': 'CONFIGURED', 'recording': True}}

        self.service.evaluate = recording
        t0 = datetime(2026, 10, 15, 13, tzinfo=timezone.utc)
        self.arun(self.service.tick(t0))
        self.assertEqual(calls, [targets])
        self.assertEqual(state.report_done, {targets[0]})
        # Immediate retry is throttled.
        self.arun(self.service.tick(datetime(2026, 10, 15, 13, 1, tzinfo=timezone.utc)))
        self.assertEqual(len(calls), 1)
        # After retry interval only failed target is retried.
        self.arun(self.service.tick(datetime(2026, 10, 15, 13, 6, tzinfo=timezone.utc)))
        self.assertEqual(calls[-1], [targets[1]])
        self.assertEqual(state.report_done, set(targets))

    def test_activity_reset_clears_users_and_saved_state(self):
        state = self.service.state
        state.observe_activity_ids(['a'])
        state.record_demand('u1')
        self.service._save()
        self.service.state = service_core.HospitalServiceState(None)
        # Reinitialize from disk via fresh instance
        reloaded = HospitalService(FakePlugin(self.state_path))
        reloaded.state.baseline_initialized = True
        reloaded.state.seen_activity_ids = {'a'}
        reloaded.state.demand_users = {'u1'}
        self.assertTrue(reloaded.state.observe_activity_ids(['a', 'b']))
        self.assertEqual(reloaded.state.demand_count, 0)


if __name__ == '__main__':
    unittest.main()
