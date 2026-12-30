import asyncio
import importlib
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / 'plugins' / 'astrbot_plugin_hospital_proactive'


def load_main():
    names = ['astrbot', 'astrbot.api', 'astrbot.api.event', 'astrbot.api.star',
             'astrbot.core', 'astrbot.core.agent', 'astrbot.core.agent.message',
             'astrbot.core.message', 'astrbot.core.message.components', 'test_proactive']
    modules = {name: types.ModuleType(name) for name in names}
    modules['astrbot.api'].AstrBotConfig = dict
    modules['astrbot.api'].logger = types.SimpleNamespace(
        info=lambda *args, **kwargs: None, warning=lambda *args, **kwargs: None)

    class Filter:
        class EventMessageType:
            ALL = 'ALL'

        @staticmethod
        def event_message_type(*args, **kwargs):
            return lambda fn: fn

        @staticmethod
        def on_llm_request(*args, **kwargs):
            return lambda fn: fn

        @staticmethod
        def on_llm_response(*args, **kwargs):
            return lambda fn: fn

        @staticmethod
        def on_decorating_result(*args, **kwargs):
            return lambda fn: fn

        @staticmethod
        def after_message_sent(*args, **kwargs):
            return lambda fn: fn

    modules['astrbot.api.event'].AstrMessageEvent = type('AstrMessageEvent', (), {})
    modules['astrbot.api.event'].filter = Filter
    modules['astrbot.api.star'].Context = type('Context', (), {})
    modules['astrbot.api.star'].Star = type('Star', (), {})
    modules['astrbot.api.star'].register = lambda *args, **kwargs: (lambda cls: cls)
    modules['astrbot.core.agent.message'].TextPart = type('TextPart', (), {})
    modules['astrbot.core.message.components'].At = type('At', (), {})
    modules['astrbot.core.message.components'].Plain = type('Plain', (), {})
    modules['test_proactive'].__path__ = [str(ROOT)]
    with patch.dict(sys.modules, modules):
        return importlib.import_module('test_proactive.main')


main = load_main()


class IntervalOpenTest(unittest.TestCase):
    def test_first_reply_is_allowed(self):
        self.assertTrue(main.interval_open(0, 1000, 3600))

    def test_blocks_before_one_hour_and_allows_at_boundary(self):
        self.assertFalse(main.interval_open(1000, 4599, 3600))
        self.assertTrue(main.interval_open(1000, 4600, 3600))

    def test_zero_interval_disables_limit(self):
        self.assertTrue(main.interval_open(1000, 1001, 0))


class ReplyIntervalTest(unittest.TestCase):
    def instance(self, value):
        obj = main.HospitalProactive.__new__(main.HospitalProactive)
        obj.config = {'user_reply_interval_seconds': value}
        return obj

    def test_default_and_configured_value(self):
        self.assertEqual(self.instance(3600).reply_interval(), 3600)
        self.assertEqual(self.instance(0).reply_interval(), 0)

    def test_invalid_value_falls_back_to_one_hour(self):
        self.assertEqual(self.instance('bad').reply_interval(), 3600)
        self.assertEqual(self.instance(None).reply_interval(), 3600)


class ProactiveHintTest(unittest.TestCase):
    def test_hint_is_appended_after_body(self):
        self.assertEqual(main.with_proactive_hint('检查电源'),
                         '检查电源\n\n`如需继续提问，请 @ 我`')

    def test_hint_is_not_duplicated(self):
        once = main.with_proactive_hint('检查电源')
        self.assertEqual(main.with_proactive_hint(once), once)

    def test_empty_body_only_contains_hint(self):
        self.assertEqual(main.with_proactive_hint(''),
                         '`如需继续提问，请 @ 我`')


class MentionPrefixTest(unittest.TestCase):
    def test_qq_official_sender_is_mentioned(self):
        event = types.SimpleNamespace(
            get_platform_name=lambda: 'qq_official_webhook',
            get_sender_id=lambda: '6A5032FA41A445024A1D30D85BAF3F15',
        )
        self.assertEqual(main.mention_prefix(event),
                         '<qqbot-at-user id="6A5032FA41A445024A1D30D85BAF3F15" /> ')

    def test_other_platform_or_invalid_sender_is_skipped(self):
        other = types.SimpleNamespace(
            get_platform_name=lambda: 'aiocqhttp',
            get_sender_id=lambda: '123456',
        )
        self.assertEqual(main.mention_prefix(other), '')
        invalid = types.SimpleNamespace(
            get_platform_name=lambda: 'qq_official_webhook',
            get_sender_id=lambda: 'bad" id="x',
        )
        self.assertEqual(main.mention_prefix(invalid), '')


class ProactiveResponseMentionTest(unittest.TestCase):
    SENDER = '6A5032FA41A445024A1D30D85BAF3F15'
    MENTION = f'<qqbot-at-user id="{SENDER}" /> '

    class Event:
        def __init__(self):
            self.extra = {
                '_hospital_proactive_candidate': True,
                '_hospital_help_input': '换热点也不行',
            }
            self.unified_msg_origin = 'default_1:GroupMessage:group'
            self.message_obj = types.SimpleNamespace(
                message_id='m1', sender=types.SimpleNamespace(nickname='u'))
            self._has_send_oper = False
            self.sent = []

        def get_extra(self, key, default=None):
            return self.extra.get(key, default)

        def set_extra(self, key, value):
            self.extra[key] = value

        def get_sender_id(self):
            return ProactiveResponseMentionTest.SENDER

        def get_platform_name(self):
            return 'qq_official_webhook'

        def is_stopped(self):
            return False

        def plain_result(self, text):
            return ('plain', text)

        async def send(self, result):
            self.sent.append(result)

    class Service:
        def __init__(self, buttons, direct):
            self.buttons = buttons
            self.direct = direct
            self.direct_texts = []

        async def build_reply(self, event, answer):
            return {'body': answer, 'buttons': self.buttons}

        def finalize_text(self, composed, *, fallback=False, proactive=False):
            return composed['body'] + (' [fallback]' if fallback else '') + ' [proactive]'

        async def send_with_buttons(self, event, text, buttons):
            self.direct_texts.append(text)
            return self.direct

    def plugin(self, service):
        obj = main.HospitalProactive.__new__(main.HospitalProactive)
        obj.config = {}
        obj.group_sends = {}
        obj.count = lambda *args, **kwargs: None
        obj.trace = lambda *args, **kwargs: None
        obj.finish = lambda event: None
        obj.user = lambda event: {'messages': []}
        obj.hospital_service = lambda: service
        obj.hospital_pc_plugin = lambda: None
        return obj

    @staticmethod
    def response():
        return types.SimpleNamespace(
            completion_text=json.dumps({'action': 'answer', 'answer': '排查正文'}, ensure_ascii=False),
            result_chain=None,
            reasoning_content='')

    def test_button_markdown_mentions_sender_without_polluting_memory(self):
        event = self.Event()
        service = self.Service({'docs_url': 'https://pczafu.cn/handbook/'}, direct=True)
        state = {'messages': []}
        plugin = self.plugin(service)
        plugin.user = lambda event: state
        asyncio.run(plugin.response(event, self.response()))
        self.assertEqual(service.direct_texts, [self.MENTION + '排查正文 [proactive]'])
        self.assertEqual(event.sent, [])
        self.assertEqual(state['messages'][0]['assistant'], '排查正文 [proactive]')

    def test_fallback_plain_reply_mentions_sender(self):
        event = self.Event()
        service = self.Service({'docs_url': 'https://pczafu.cn/handbook/'}, direct=False)
        asyncio.run(self.plugin(service).response(event, self.response()))
        self.assertEqual(service.direct_texts, [self.MENTION + '排查正文 [proactive]'])
        self.assertEqual(event.sent, [('plain', self.MENTION + '排查正文 [fallback] [proactive]')])

    def test_buttonless_reply_mentions_sender(self):
        event = self.Event()
        service = self.Service(None, direct=True)
        asyncio.run(self.plugin(service).response(event, self.response()))
        self.assertEqual(event.sent, [('plain', self.MENTION + '排查正文 [proactive]')])


if __name__ == '__main__':
    unittest.main()
