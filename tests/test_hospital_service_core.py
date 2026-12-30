import importlib.util
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / 'plugins' / 'astrbot_plugin_pc_hospital'
spec = importlib.util.spec_from_file_location('hospital_service_core_test', ROOT / 'service_core.py')
core = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = core
spec.loader.exec_module(core)

NOW = datetime(2026, 10, 15, 4, 0, tzinfo=timezone.utc)


def activity(uid, status, when, remaining=5):
    return {
        'id': uid,
        'title': '活动' + uid[-1],
        'location': 'A1',
        'activityAt': when,
        'status': status,
        'capacity': 10,
        'registeredCount': 10 - remaining,
        'remaining': remaining,
    }


class RepairIntentTest(unittest.TestCase):
    def test_explicit_service_requests_are_detected(self):
        for text in ['可以来清灰吗？', '下次活动是什么时候', '可以换硅脂吗', '电脑蓝屏了能修吗',
                     '东湖校区那边今天能送过去修吗', '笔记本能修吗', '这台笔记本坏了能修吗',
                     '主机能修吗', '机子能修吗', '能帮忙修吗', '能帮修吗', '可以修理吗',
                     '修理一下电脑', '维修我的电脑', '修笔记本多少钱', '预约维修', '怎么预约',
                     '电脑医院可以预约吗']:
            self.assertTrue(core.is_repair_request(text), text)

    def test_generic_troubleshooting_is_not_a_service_request(self):
        for text in ['电脑蓝屏了怎么办', '换热点也不行', '客户端登不上怎么办',
                     '电脑一直重启怎么办', '学校开放日今天开放吗',
                     '后来修改了设置还是不行', '原来修过还是不行', '本来修好了又坏了',
                     '电脑清灰后开不了机怎么办', '换硅脂后温度更高怎么办',
                     '这个软件用来修图挺好的', '后来用软件来修复了', '想看清灰教程',
                     '想学换硅脂', '电脑能修图吗', '笔记本能修图吗',
                     '怎么报名四六级', '怎么预约图书馆研讨室']:
            self.assertFalse(core.is_repair_request(text), text)
            self.assertEqual(core.regex_intent(text), {'service': False, 'shop': False})

    def test_examples_duty_and_activity(self):
        for text in ['佬们，A区的电脑医院还待客吗？', 'A区电脑医院今天值班吗？', 'A区电脑医院还开吗？',
                     '今天有维修活动吗？']:
            self.assertTrue(core.is_repair_request(text), text)

    def test_plain_chat_is_not_request(self):
        for text in ['今天天气不错', '刚刚那个梗好笑', '谢谢',
                     '学校附近有推荐的维修店吗', '清灰店铺推荐一个', '去哪修电脑']:
            self.assertFalse(core.is_repair_request(text), text)

    def test_shop_intent_and_regex_intent_labels(self):
        for text in ['学校附近有推荐的维修店吗', '清灰店铺推荐一个', '去哪修电脑', '修电脑的地方在哪',
                     '学校旁边有没有靠谱的修理铺推荐', '电脑维修店可以预约吗', '电脑维修店怎么预约']:
            self.assertTrue(core.shop_intent(text), text)
            self.assertEqual(core.regex_intent(text), {'service': False, 'shop': True})
        self.assertEqual(core.regex_intent('佬们，A区的电脑医院还待客吗？'),
                         {'service': True, 'shop': False})
        self.assertEqual(core.regex_intent('今天天气不错'), {'service': False, 'shop': False})
        self.assertEqual(core.regex_intent('学校开放日今天开放吗'), {'service': False, 'shop': False})
        self.assertTrue(core.is_repair_request('修电脑的话可以来吗'))
        self.assertFalse(core.shop_intent('修电脑的话可以来吗'))

    def test_merge_intent_keeps_positive_ai_and_regex_fallback(self):
        self.assertEqual(core.merge_intent({'service': False, 'shop': False},
                                           {'service': True, 'shop': False}),
                         {'service': True, 'shop': False})
        self.assertEqual(core.merge_intent({'service': True, 'shop': True},
                                           {'service': False, 'shop': False}),
                         {'service': True, 'shop': True})
        self.assertEqual(core.merge_intent({'service': False, 'shop': True},
                                           {'service': True, 'shop': False}),
                         {'service': False, 'shop': True})
        self.assertEqual(core.merge_intent(None, {'service': False, 'shop': True}),
                         {'service': False, 'shop': True})


class IntentResponseTest(unittest.TestCase):
    def test_parse_valid_json_and_fenced(self):
        self.assertEqual(core.parse_intent_response('{"service":true,"shop":false}'),
                         {'service': True, 'shop': False})
        self.assertEqual(core.parse_intent_response('```json\n{"service":false,"shop":true}\n```'),
                         {'service': False, 'shop': True})
        self.assertEqual(core.parse_intent_response('{"service":false,"shop":false}'),
                         {'service': False, 'shop': False})

    def test_invalid_response_raises(self):
        for raw in ['', 'yes', '{"service":"true","shop":false}', '{"service":true}']:
            with self.assertRaises(ValueError):
                core.parse_intent_response(raw)

    def test_payload_limits_text_and_requests_json(self):
        payload = core.intent_payload(core.DEFAULT_INTENT_MODEL, '电脑医院' * 400)
        self.assertEqual(payload['model'], core.DEFAULT_INTENT_MODEL)
        self.assertEqual(core.normalize_intent_model('cn:hy3'), core.DEFAULT_INTENT_MODEL)
        self.assertEqual(payload['max_tokens'], 32)
        self.assertEqual(payload['temperature'], 0)
        content = payload['messages'][0]['content']
        self.assertIn('输出严格 JSON 对象', content)
        self.assertLess(len(content), 1200)


class ActivitySelectionTest(unittest.TestCase):
    def test_prefers_earliest_open_with_remaining_and_skips_full_open(self):
        rows = [
            activity('00000000-0000-4000-8000-000000000001', 'FULL', '2026-10-20T04:00:00Z', 0),
            activity('00000000-0000-4000-8000-000000000002', 'UPCOMING', '2026-10-18T04:00:00Z', 5),
            activity('00000000-0000-4000-8000-000000000003', 'OPEN', '2026-10-21T04:00:00Z', 5),
            activity('00000000-0000-4000-8000-000000000004', 'OPEN', '2026-10-19T04:00:00Z', 3),
            activity('00000000-0000-4000-8000-000000000005', 'OPEN', '2026-10-22T04:00:00Z', 0),
        ]
        picked = core.select_next_activity(rows, NOW)
        self.assertEqual(picked['kind'], 'available')
        self.assertEqual(picked['status'], 'OPEN')
        self.assertEqual(picked['activity']['id'], '00000000-0000-4000-8000-000000000004')
        self.assertEqual(picked['url'], 'https://pczafu.cn/repair-activities/00000000-0000-4000-8000-000000000004')

    def test_falls_back_to_upcoming_when_no_open_available(self):
        rows = [
            activity('00000000-0000-4000-8000-000000000001', 'OPEN', '2026-10-20T04:00:00Z', 0),
            activity('00000000-0000-4000-8000-000000000002', 'UPCOMING', '2026-10-22T04:00:00Z', 2),
            activity('00000000-0000-4000-8000-000000000003', 'UPCOMING', '2026-10-21T04:00:00Z', 1),
        ]
        picked = core.select_next_activity(rows, NOW)
        self.assertEqual(picked['kind'], 'available')
        self.assertEqual(picked['status'], 'UPCOMING')
        self.assertEqual(picked['activity']['id'], '00000000-0000-4000-8000-000000000003')

    def test_only_full_reports_nearest_full(self):
        rows = [
            activity('00000000-0000-4000-8000-000000000001', 'FULL', '2026-10-20T04:00:00Z', 0),
            activity('00000000-0000-4000-8000-000000000002', 'FULL', '2026-10-18T04:00:00Z', 0),
            activity('00000000-0000-4000-8000-000000000003', 'CLOSED', '2026-10-17T04:00:00Z', 5),
            activity('00000000-0000-4000-8000-000000000004', 'ENDED', '2026-10-16T04:00:00Z', 5),
        ]
        picked = core.select_next_activity(rows, NOW)
        self.assertEqual(picked['kind'], 'full')
        self.assertEqual(picked['activity']['id'], '00000000-0000-4000-8000-000000000002')

    def test_ignores_past_activities(self):
        rows = [
            activity('00000000-0000-4000-8000-000000000001', 'OPEN', '2026-10-14T04:00:00Z', 3),
            activity('00000000-0000-4000-8000-000000000002', 'FULL', '2026-10-13T04:00:00Z', 0),
        ]
        self.assertEqual(core.select_next_activity(rows, NOW)['kind'], 'none')

    def test_open_or_upcoming_with_zero_remaining_counts_as_full(self):
        rows = [
            activity('00000000-0000-4000-8000-000000000001', 'OPEN', '2026-10-20T04:00:00Z', 0),
            activity('00000000-0000-4000-8000-000000000002', 'UPCOMING', '2026-10-18T04:00:00Z', 0),
        ]
        picked = core.select_next_activity(rows, NOW)
        self.assertEqual(picked['kind'], 'full')
        self.assertEqual(picked['activity']['id'], '00000000-0000-4000-8000-000000000002')

    def test_closed_ended_only_is_none(self):
        rows = [
            activity('00000000-0000-4000-8000-000000000001', 'CLOSED', '2026-10-20T04:00:00Z', 5),
            activity('00000000-0000-4000-8000-000000000002', 'ENDED', '2026-10-18T04:00:00Z', 5),
        ]
        self.assertEqual(core.select_next_activity(rows, NOW)['kind'], 'none')


class DocLinkTest(unittest.TestCase):
    def test_page_url_and_title(self):
        source = 'DOC__src__Manual__ThirdPartyRepair.md'
        self.assertEqual(core.doc_page_url(source),
                         'https://pczafu.cn/handbook/Manual/ThirdPartyRepair.html')
        self.assertIsNone(core.doc_page_url('CASE-000001'))
        self.assertIsNone(core.doc_page_url('DOC__src__..__evil.md'))
        self.assertEqual(core.doc_title('【电医技术文档】学校周边第三方维修点\n来源：x'), '学校周边第三方维修点')

    def test_inline_links_only_for_cited_docs_and_never_case(self):
        hits = [
            {'source': 'DOC__src__Manual__ThirdPartyRepair.md', 'title': '学校周边第三方维修点',
             'url': 'https://pczafu.cn/handbook/Manual/ThirdPartyRepair.html', 'content': ''},
            {'source': 'CASE-000001', 'title': '案例', 'url': None, 'content': ''},
        ]
        answer = '可以先看《学校周边第三方维修点》，CASE-000001 里也有类似记录。'
        block = core.inline_doc_links(answer, hits)
        self.assertIn('《学校周边第三方维修点》 https://pczafu.cn/handbook/Manual/ThirdPartyRepair.html', block)
        self.assertNotIn('github', block.lower())
        self.assertNotIn('CASE-', block)
        self.assertEqual(core.inline_doc_links('没有引用文档', hits), '')

    def test_ambiguous_or_missing_mapping_skips_whole_link_block(self):
        hits = [
            {'source': 'DOC__src__A__Same.md', 'title': '同名文档', 'url': 'https://pczafu.cn/handbook/A/Same.html'},
            {'source': 'DOC__src__B__Same.md', 'title': '同名文档', 'url': 'https://pczafu.cn/handbook/B/Same.html'},
        ]
        self.assertEqual(core.inline_doc_links('参考《同名文档》', hits), '')
        broken = [{'source': 'DOC__src__X.md', 'title': '某文档', 'url': None}]
        self.assertEqual(core.inline_doc_links('参考《某文档》', broken), '')
        self.assertEqual(core.used_doc_hits('参考《某文档》', broken), [])
        self.assertFalse(core.resolve_doc_references('参考《某文档》', broken)['usable'])

    def test_mixed_ambiguous_title_suppresses_whole_link_block(self):
        hits = [
            {'source': 'DOC__src__A__Same.md', 'title': '同名文档', 'url': 'https://pczafu.cn/handbook/A/Same.html'},
            {'source': 'DOC__src__B__Same.md', 'title': '同名文档', 'url': 'https://pczafu.cn/handbook/B/Same.html'},
            {'source': 'DOC__src__Manual__Rules.md', 'title': '维修守则', 'url': 'https://pczafu.cn/handbook/Manual/Rules.html'},
        ]
        self.assertEqual(core.inline_doc_links('参考《同名文档》和《维修守则》', hits), '')
        self.assertEqual(core.used_doc_hits('参考《同名文档》和《维修守则》', hits), [])

    def test_markdown_title_normalization(self):
        hits = [{'source': 'DOC__src__Manual__Rules.md', 'title': '**维修守则**',
                 'url': 'https://pczafu.cn/handbook/Manual/Rules.html'}]
        self.assertIn('《维修守则》 https://pczafu.cn/handbook/Manual/Rules.html',
                      core.inline_doc_links('请遵守《维修守则》。', hits))

    def test_collect_only_official_doc_hits(self):
        items = [
            {'source': 'DOC__src__Basics__Hardware.md', 'content': '【电医技术文档】硬件组成简介\n正文'},
            {'source': 'CASE-000001', 'content': '案例正文'},
        ]
        hits = core.collect_doc_hits(items)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]['title'], '硬件组成简介')
        self.assertEqual(hits[0]['url'], 'https://pczafu.cn/handbook/Basics/Hardware.html')


class DecisionTest(unittest.TestCase):
    def setUp(self):
        self.available = {'kind': 'available', 'url': 'https://pczafu.cn/repair-activities/x', 'activity': {}}
        self.full = {'kind': 'full', 'activity': {'_when': NOW, 'title': '活动'}}
        self.recording = {'startDate': '2026-09-01', 'source': 'CONFIGURED', 'recording': True}
        self.holiday = {'startDate': '2026-09-01', 'source': 'CONFIGURED', 'recording': False}

    def test_available_has_button_no_count(self):
        d = core.reply_service_decision(self.available, self.recording)
        self.assertEqual(d['notice'], '')
        self.assertEqual(d['activity_url'], 'https://pczafu.cn/repair-activities/x')
        self.assertFalse(d['record'])

    def test_full_counts_when_recording(self):
        d = core.reply_service_decision(self.full, self.recording)
        self.assertEqual(d['notice'], core.FULL_NOTICE)
        self.assertIsNone(d['activity_url'])
        self.assertTrue(d['record'])
        self.assertFalse(core.reply_service_decision(self.full, self.holiday)['record'])

    def test_none_records_or_uses_holiday_text(self):
        d = core.reply_service_decision({'kind': 'none'}, self.recording)
        self.assertIn('需求已被记录', d['notice'])
        self.assertTrue(d['record'])
        h = core.reply_service_decision({'kind': 'none'}, self.holiday)
        self.assertEqual(h['notice'], core.HOLIDAY_TEXT)
        self.assertFalse(h['record'])
        unknown = core.reply_service_decision({'kind': 'none'}, None)
        self.assertEqual(unknown['notice'], core.NO_ACTIVITY_UNKNOWN_NOTICE)
        self.assertFalse(unknown['record'])

    def test_api_error_never_counts(self):
        d = core.reply_service_decision({'kind': 'error'}, self.recording)
        self.assertEqual(d['notice'], core.ACTIVITY_UNAVAILABLE_NOTICE)
        self.assertFalse(d['record'])

    def test_keyboard_and_fallback_links(self):
        keyboard = core.build_keyboard('https://pczafu.cn/repair-activities/x', core.DOCS_URL)
        rows = keyboard['content']['rows']
        self.assertEqual(len(rows), 2)
        labels = [row['buttons'][0]['render_data']['label'] for row in rows]
        self.assertEqual(labels, ['预约活动', '电医文档'])
        self.assertEqual(rows[0]['buttons'][0]['action']['type'], 0)
        self.assertEqual(rows[0]['buttons'][0]['action']['data'], 'https://pczafu.cn/repair-activities/x')
        self.assertEqual(core.build_keyboard(None, None), None)
        links = core.fallback_link_text('https://pczafu.cn/repair-activities/x', None)
        self.assertIn('预约活动：https://pczafu.cn/repair-activities/x', links)

    def test_holiday_reminder_windows(self):
        self.assertEqual(core.holiday_reminder_window('2026-09-01'), ('2026-08-25', '2026-08-31'))
        self.assertEqual(core.holiday_reminder_window('2027-02-27'), ('2027-02-13', '2027-02-19'))


class ServiceStateTest(unittest.TestCase):
    def test_activity_baseline_and_reset(self):
        state = core.HospitalServiceState()
        self.assertFalse(state.observe_activity_ids(['a', 'b']))
        self.assertTrue(state.baseline_initialized)
        state.record_demand('u1')
        state.record_demand('u1')
        state.record_demand('u2')
        self.assertEqual(state.demand_count, 2)
        # Existing IDs do not reset.
        self.assertFalse(state.observe_activity_ids(['a', 'b']))
        self.assertEqual(state.demand_count, 2)
        # Newly observed non-deleted activity resets counter.
        self.assertTrue(state.observe_activity_ids(['a', 'b', 'c']))
        self.assertEqual(state.demand_count, 0)
        # Removing an activity does not reset or lose baseline membership.
        self.assertFalse(state.observe_activity_ids(['a', 'b', 'c']))
        self.assertFalse(state.observe_activity_ids(['a', 'b']))
        self.assertFalse(state.observe_activity_ids(['a', 'b', 'c']))

    def test_popup_cooldown_per_origin_and_user(self):
        state = core.HospitalServiceState()
        self.assertTrue(state.claim_popup('g1', 'u1', 1000))
        self.assertFalse(state.claim_popup('g1', 'u1', 4599))
        self.assertTrue(state.claim_popup('g1', 'u1', 4600))
        self.assertTrue(state.claim_popup('g2', 'u1', 4600))

    def test_state_serialization_roundtrip(self):
        state = core.HospitalServiceState()
        state.observe_activity_ids(['a'])
        state.record_demand('u1')
        state.claim_popup('g', 'u', 100)
        state.report_date = '2026-10-15'
        state.report_done = {'g1'}
        state.reminder_date = '2026-08-26'
        state.reminder_done = {'g2'}
        restored = core.HospitalServiceState(state.to_dict())
        self.assertEqual(restored.demand_count, 1)
        self.assertEqual(restored.seen_activity_ids, {'a'})
        self.assertEqual(restored.report_date, '2026-10-15')
        self.assertEqual(restored.report_done, {'g1'})
        self.assertEqual(restored.reminder_date, '2026-08-26')
        self.assertEqual(restored.reminder_done, {'g2'})


if __name__ == '__main__':
    unittest.main()
