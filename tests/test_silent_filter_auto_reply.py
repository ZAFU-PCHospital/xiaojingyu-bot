import asyncio
import importlib
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / 'plugins' / 'astrbot_plugin_silent_filter'


def load_main():
    names = [
        'astrbot', 'astrbot.api', 'astrbot.api.event', 'astrbot.api.message_components',
        'astrbot.api.star', 'astrbot.core', 'astrbot.core.star', 'astrbot.core.star.filter',
        'astrbot.core.star.filter.custom_filter', 'test_silent_filter',
    ]
    modules = {name: types.ModuleType(name) for name in names}
    modules['astrbot.api'].logger = types.SimpleNamespace(
        info=lambda *args, **kwargs: None, warning=lambda *args, **kwargs: None)

    class Filter:
        @staticmethod
        def custom_filter(*args, **kwargs):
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

    class Plain:
        def __init__(self, text=''):
            self.text = text

    class At:
        def __init__(self, qq=''):
            self.qq = qq

    class AtAll(At):
        pass

    class Image:
        pass

    modules['astrbot.api.event'].AstrMessageEvent = type('AstrMessageEvent', (), {})
    modules['astrbot.api.event'].filter = Filter
    modules['astrbot.api.message_components'].Plain = Plain
    modules['astrbot.api.message_components'].At = At
    modules['astrbot.api.message_components'].AtAll = AtAll
    modules['astrbot.api.message_components'].Image = Image
    modules['astrbot.api.star'].Context = type('Context', (), {})
    modules['astrbot.api.star'].Star = type('Star', (), {})
    modules['astrbot.api.star'].register = lambda *args, **kwargs: (lambda cls: cls)
    modules['astrbot.core.star.filter.custom_filter'].CustomFilter = type('CustomFilter', (), {})
    modules['test_silent_filter'].__path__ = [str(ROOT)]
    with patch.dict(sys.modules, modules):
        return importlib.import_module('test_silent_filter.main')


main = load_main()


class FakeEvent:
    def __init__(self, parts, origin='default_1:GroupMessage:g'):
        self.parts = parts
        self.unified_msg_origin = origin
        self.is_at_or_wake_command = False
        self.stopped = False
        self.llm_flag = None
        self.extra = {}
        self.message_obj = types.SimpleNamespace(raw_message={}, message_id='m1')

    def get_messages(self):
        return self.parts

    def get_sender_id(self):
        return 'u1'

    def get_self_id(self):
        return 'bot'

    def get_extra(self, key, default=None):
        return self.extra.get(key, default)

    def set_extra(self, key, value):
        self.extra[key] = value

    def stop_event(self):
        self.stopped = True

    def should_call_llm(self, flag):
        self.llm_flag = flag


class FriendStickerSkipTest(unittest.TestCase):
    def run_handler(self, event, probability=1.0):
        plugin = main.SilentFilterPlugin.__new__(main.SilentFilterPlugin)
        with patch.object(main, '_AUTO_REPLY_SESSIONS', {event.unified_msg_origin}), \
                patch.object(main, '_AUTO_REPLY_PROBABILITY', probability):
            asyncio.run(main.SilentFilterPlugin.maybe_reply_to_friend_group(plugin, event))

    def test_placeholder_text_is_not_eligible(self):
        self.assertEqual(main.friend_text([main.Plain('[表情]'), main.Plain('[表情:满头问号]')]), '')
        self.assertEqual(main.friend_text([main.Plain('[表情:[满头问号]]')]), '')
        self.assertEqual(main.friend_text([
            main.Plain('[表情:[满头问号]]'), main.Plain('[表情:[doge]]'), main.Plain('[图片]')]), '')
        self.assertEqual(main.friend_text([main.Plain('[表情:[满头问号]] 哈哈')]), '哈哈')

    def test_sticker_message_with_placeholder_and_image_does_not_wake(self):
        for placeholder in ('[表情:满头问号]', '[表情:[满头问号]]'):
            event = FakeEvent([main.Plain(placeholder), main.Image()])
            self.run_handler(event)
            self.assertFalse(event.is_at_or_wake_command)
            self.assertFalse(event.stopped)
            self.assertIsNone(event.llm_flag)

    def test_pure_image_does_not_wake(self):
        event = FakeEvent([main.Image()])
        self.run_handler(event)
        self.assertFalse(event.is_at_or_wake_command)
        self.assertFalse(event.stopped)

    def test_face_only_text_is_stopped(self):
        for placeholder in ('[表情]', '[表情:[满头问号]]'):
            event = FakeEvent([main.Plain(placeholder)])
            self.run_handler(event)
            self.assertFalse(event.is_at_or_wake_command)
            self.assertTrue(event.stopped)

    def test_real_text_still_auto_replies(self):
        event = FakeEvent([main.Plain('今天天气不错')])
        self.run_handler(event)
        self.assertTrue(event.is_at_or_wake_command)
        self.assertFalse(event.stopped)
        self.assertIs(event.llm_flag, False)
        self.assertTrue(event.get_extra('_friend_auto_reply', False))

    def test_direct_mention_is_left_for_normal_reply(self):
        event = FakeEvent([main.At(qq='bot'), main.Plain('看图')])
        self.run_handler(event)
        self.assertFalse(event.is_at_or_wake_command)
        self.assertFalse(event.stopped)
        self.assertIsNone(event.llm_flag)

    def test_mention_other_user_is_stopped(self):
        event = FakeEvent([main.At(qq='someone'), main.Plain('你好')])
        self.run_handler(event)
        self.assertTrue(event.stopped)
        self.assertFalse(event.is_at_or_wake_command)

    def test_other_session_is_filtered_out(self):
        event = FakeEvent([main.Plain('今天天气不错')], origin='default_1:GroupMessage:other')
        scope = main.FriendAutoReplyScope()
        with patch.object(main, '_AUTO_REPLY_SESSIONS', {'default_1:GroupMessage:g'}):
            self.assertFalse(scope.filter(event, {}))
            self.assertTrue(scope.filter(FakeEvent([], origin='default_1:GroupMessage:g'), {}))

    def test_proactive_prompt_only_applies_to_auto_reply_events(self):
        plugin = main.SilentFilterPlugin.__new__(main.SilentFilterPlugin)
        with patch.object(main, '_AUTO_REPLY_SESSIONS', {'default_1:GroupMessage:g'}):
            auto = FakeEvent([main.Plain('今天天气不错')])
            auto.set_extra('_friend_auto_reply', True)
            auto_req = types.SimpleNamespace(system_prompt='基础')
            asyncio.run(main.SilentFilterPlugin.focus_friend_chat_on_text(plugin, auto, auto_req))
            self.assertIn('不要主动描述', auto_req.system_prompt)

            direct = FakeEvent([main.At(qq='bot'), main.Plain('看图')])
            direct_req = types.SimpleNamespace(system_prompt='基础')
            asyncio.run(main.SilentFilterPlugin.focus_friend_chat_on_text(plugin, direct, direct_req))
            self.assertEqual(direct_req.system_prompt, '基础')


if __name__ == '__main__':
    unittest.main()
