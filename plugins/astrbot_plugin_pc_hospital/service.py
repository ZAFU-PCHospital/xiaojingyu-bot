"""Live hospital activity/calendar queries, demand tracking and QQ button delivery."""
from __future__ import annotations

import asyncio
import json
import random
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from astrbot.api import logger

from .policy import with_disclaimer
from .service_core import (
    DOCS_URL,
    ORIGIN,
    HospitalServiceState,
    build_keyboard,
    fallback_link_text,
    holiday_reminder_window,
    inline_doc_links,
    intent_payload,
    merge_intent,
    normalize_intent_model,
    parse_intent_response,
    regex_intent,
    reply_service_decision,
    resolve_doc_references,
    select_next_activity,
    shanghai_date,
    shanghai_now,
)

PROACTIVE_HINT = "`如需继续提问，请 @ 我`"
INTENT_FAILURE_BACKOFF_SECONDS = 60


class HospitalService:
    def __init__(self, plugin):
        self.plugin = plugin
        self.config = plugin.config
        self.base_url = str(self.config.get("website_base_url") or ORIGIN).rstrip("/")
        override = self.config.get("service_state_path")
        if isinstance(override, str) and override.strip():
            self.state_path = Path(override)
        else:
            root = Path(__file__).resolve().parents[2] / "plugin_data/astrbot_plugin_pc_hospital"
            root.mkdir(parents=True, exist_ok=True)
            self.state_path = root / "service_state.json"
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            raw = None
        self.state = HospitalServiceState(raw)
        self.job = None
        self._report_retry_after = 0.0
        self._reminder_retry_after = 0.0
        self.intent_enabled = bool(self.config.get("service_intent_enabled", True))
        self.intent_model = normalize_intent_model(
            self.config.get("service_intent_model") or ""
        )
        try:
            self.intent_timeout = max(1, min(30, int(self.config.get("service_intent_timeout_seconds", 5))))
        except (TypeError, ValueError):
            self.intent_timeout = 5
        override = self.config.get("service_intent_private_config_path")
        if isinstance(override, str) and override.strip():
            self.intent_credentials_path = Path(override)
        else:
            self.intent_credentials_path = (
                Path(__file__).resolve().parents[2]
                / "plugin_data/hospital_proactive/credentials.private.json"
            )
        self._intent_credentials = None
        self._intent_fail_until = 0.0

    def enabled(self):
        return bool(self.config.get("service_enabled", True))

    async def start(self):
        if self.job is None and self.enabled():
            self.job = asyncio.create_task(self.background())

    async def close(self):
        if self.job:
            self.job.cancel()
            await asyncio.gather(self.job, return_exceptions=True)
            self.job = None
        self._save()

    def _save(self):
        try:
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.state.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            try:
                tmp.chmod(0o600)
            except OSError:
                pass
            tmp.replace(self.state_path)
        except OSError as exc:
            logger.warning("hospital service state save failed: %s", type(exc).__name__)

    @staticmethod
    def _valid_sessions(values):
        result = []
        for item in values if isinstance(values, list) else []:
            origin = str(item)
            parts = origin.split(":", 2)
            if len(parts) == 3 and parts[1] == "GroupMessage" and re.fullmatch(r"[0-9A-Fa-f]{32}", parts[2]):
                if origin not in result:
                    result.append(origin)
        return result

    def management_sessions(self):
        configured = self.config.get("management_sessions") or []
        result = self._valid_sessions(configured)
        if result:
            return result
        if configured:
            logger.warning("hospital service configured management_sessions invalid; falling back to whale_features")
        path = Path(__file__).resolve().parents[2] / "config" / "astrbot_plugin_whale_features_config.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            return self._valid_sessions(data.get("management_sessions") or [])
        except (OSError, ValueError):
            return []

    async def _get_envelope(self, path):
        timeout = aiohttp.ClientTimeout(total=6)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
            async with session.get(self.base_url + path, allow_redirects=False) as response:
                if response.status != 200:
                    raise ValueError(f"HTTP {response.status}")
                if response.content_type != "application/json":
                    raise ValueError("non-json response")
                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    raw.extend(chunk)
                    if len(raw) > 1_000_000:
                        raise ValueError("response too large")
                body = json.loads(bytes(raw))
                if not isinstance(body, dict) or body.get("success") is not True:
                    raise ValueError("api failure")
                return body

    async def _get_json(self, path):
        return (await self._get_envelope(path)).get("data")

    async def _activities_with_pagination(self):
        rows = []
        page = 1
        total_pages = 1
        while page <= min(total_pages, 10):
            body = await self._get_envelope(f"/api/v1/repair-activities?page={page}&pageSize=100")
            if not isinstance(body.get("data"), list):
                raise ValueError("activities missing")
            rows.extend(body["data"])
            pagination = ((body.get("meta") or {}).get("pagination") or {})
            total_pages = int(pagination.get("totalPages") or 1)
            page += 1
        return rows

    async def _calendar(self):
        data = await self._get_json("/api/v1/school-calendar")
        if not isinstance(data, dict) or not isinstance(data.get("startDate"), str):
            raise ValueError("calendar missing")
        if not isinstance(data.get("recording"), bool) or data.get("source") not in ("CONFIGURED", "FALLBACK"):
            raise ValueError("calendar invalid")
        return data

    async def _ai_intent(self, text):
        if self._intent_credentials is None:
            credentials = json.loads(self.intent_credentials_path.read_text(encoding="utf-8-sig"))
            base_url = str(credentials.get("base_url") or "").rstrip("/")
            api_key = str(credentials.get("api_key") or "")
            if not base_url or not api_key:
                raise ValueError("intent credentials missing")
            self._intent_credentials = (base_url, api_key)
        base_url, api_key = self._intent_credentials
        timeout = aiohttp.ClientTimeout(total=self.intent_timeout)
        async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
            async with session.post(
                base_url + "/chat/completions",
                json=intent_payload(self.intent_model, text),
                headers={"Authorization": "Bearer " + api_key},
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise ValueError(f"intent HTTP {response.status}")
                raw = await response.content.read(65537)
                if len(raw) >= 65537:
                    raise ValueError("intent response too large")
                data = json.loads(raw)
        choices = data.get("choices") if isinstance(data, dict) else None
        content = ((choices[0].get("message") or {}).get("content") or "") if choices else ""
        return parse_intent_response(content)

    async def classify_intent(self, text):
        local = regex_intent(text)
        value = (text or "").strip()
        if not self.intent_enabled or not value or time.monotonic() < self._intent_fail_until:
            return local
        try:
            result = await self._ai_intent(value)
            self._intent_fail_until = 0.0
            return merge_intent(result, local)
        except Exception as exc:
            self._intent_fail_until = time.monotonic() + INTENT_FAILURE_BACKOFF_SECONDS
            logger.warning("hospital service intent classifier fallback: %s", type(exc).__name__)
            return local

    async def evaluate(self, now=None):
        current = now or datetime.now(timezone.utc)
        results = await asyncio.gather(
            self._activities_with_pagination(),
            self._calendar(),
            return_exceptions=True,
        )
        activities, calendar = results
        activities_ok = isinstance(activities, list)
        calendar_ok = isinstance(calendar, dict)
        if not activities_ok:
            logger.info("hospital service activities unavailable: %s", type(activities).__name__)
        if not calendar_ok:
            logger.info("hospital service calendar unavailable: %s", type(calendar).__name__)
        next_result = select_next_activity(activities, current) if activities_ok else {"kind": "error"}
        if activities_ok:
            before = self.state.to_dict()
            ids = [row.get("id") for row in activities if isinstance(row, dict) and isinstance(row.get("id"), str)]
            if self.state.observe_activity_ids(ids):
                logger.info("hospital service new activity observed; demand counter reset")
            if self.state.to_dict() != before:
                self._save()
        return {
            "activities_ok": activities_ok,
            "calendar_ok": calendar_ok,
            "next": next_result,
            "calendar": calendar if calendar_ok else None,
        }

    def record_demand(self, event):
        if event.get_extra("_hospital_demand_recorded", False):
            return self.state.demand_count
        event.set_extra("_hospital_demand_recorded", True)
        count = self.state.record_demand(str(event.get_sender_id()))
        self._save()
        logger.info("hospital service demand recorded: count=%d", count)
        return count

    async def build_reply(self, event, answer, now=None):
        cached = event.get_extra("_hospital_composed_reply")
        if isinstance(cached, dict):
            return cached
        current = now or datetime.now(timezone.utc)
        body = (answer or "").rstrip()
        if not self.enabled():
            result = {"body": body, "buttons": None, "used_docs": False}
            event.set_extra("_hospital_composed_reply", result)
            return result
        doc_hits = event.get_extra("_hospital_doc_hits") or []
        doc_refs = resolve_doc_references(body, doc_hits)
        doc_links = inline_doc_links(body, doc_hits) if doc_refs["usable"] else ""
        if doc_links:
            body += doc_links
        activity_url = None
        if event.get_extra("_hospital_repair_request", False):
            context = event.get_extra("_hospital_service_context") or {}
            decision = reply_service_decision(context.get("next"), context.get("calendar"))
            notice = decision.get("notice") or ""
            if notice and notice not in body:
                body = (body + "\n\n" + notice).strip()
            activity_url = decision.get("activity_url")
            if decision.get("record"):
                self.record_demand(event)
        docs_url = DOCS_URL if doc_refs["usable"] else None
        buttons = None
        if activity_url or docs_url:
            origin = str(event.unified_msg_origin)
            user_id = str(event.get_sender_id())
            if self.state.claim_popup(origin, user_id, current.timestamp()):
                buttons = {"activity_url": activity_url, "docs_url": docs_url}
            self._save()
        result = {"body": body, "buttons": buttons, "used_docs": bool(docs_url)}
        event.set_extra("_hospital_composed_reply", result)
        return result

    def finalize_text(self, composed, *, fallback=False, proactive=False):
        body = composed.get("body", "")
        buttons = composed.get("buttons") if isinstance(composed.get("buttons"), dict) else None
        if fallback and buttons:
            body += fallback_link_text(buttons.get("activity_url"), buttons.get("docs_url"))
        body = with_disclaimer(body)
        if proactive:
            body = body.rstrip()
            if not body.endswith(PROACTIVE_HINT):
                body = (body + "\n\n" if body else "") + PROACTIVE_HINT
        return body

    async def send_with_buttons(self, event, text, buttons):
        keyboard = build_keyboard(
            (buttons or {}).get("activity_url"),
            (buttons or {}).get("docs_url"),
        )
        if not keyboard:
            return False
        if event.get_platform_name() != "qq_official_webhook":
            return False
        group_openid = str(event.get_group_id() or "")
        msg_id = str(getattr(event.message_obj, "message_id", "") or "")
        if not re.fullmatch(r"[0-9A-Fa-f]{32}", group_openid) or not msg_id:
            return False
        bot = getattr(event, "bot", None)
        http = getattr(bot, "http", None)
        if http is None:
            return False
        try:
            await http.check_session()
            headers = dict(http._headers)
            host = "https://sandbox.api.sgroup.qq.com" if http.is_sandbox else "https://api.sgroup.qq.com"
            payload = {
                "msg_type": 2,
                "markdown": {"content": text},
                "keyboard": keyboard,
                "msg_id": msg_id,
                "msg_seq": random.randint(1, 1_000_000_000),
            }
            timeout = aiohttp.ClientTimeout(total=10)
            async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
                async with session.post(
                    f"{host}/v2/groups/{group_openid}/messages",
                    headers=headers,
                    json=payload,
                    allow_redirects=False,
                ) as response:
                    raw = await response.content.read(65537)
                    if not 200 <= response.status < 300:
                        logger.warning("hospital button send rejected: http=%s", response.status)
                        return False
                    data = json.loads(raw)
                    ok = isinstance(data, dict) and bool(data.get("id"))
                    if not ok:
                        logger.warning("hospital button send missing receipt")
                    return ok
        except Exception as exc:
            logger.warning("hospital button send failed: %s", type(exc).__name__)
            return False

    async def _send_management(self, body, targets):
        sessions = list(targets) if targets is not None else self.management_sessions()
        if not sessions:
            logger.warning("hospital service management sessions unavailable")
            return []
        try:
            from data.plugins.astrbot_plugin_management_whale.announcements import send_once
        except Exception as exc:
            logger.warning("hospital service sender unavailable: %s", type(exc).__name__)
            return []
        accepted = []
        for origin in sessions:
            platform, kind, openid = origin.split(":", 2)
            try:
                receipt = await send_once(self.plugin.context, platform, openid, body)
                if receipt:
                    accepted.append(origin)
            except Exception as exc:
                logger.warning("hospital service management send failed: %s", type(exc).__name__)
        return accepted

    async def tick(self, now=None):
        if not self.enabled():
            return
        current = now or datetime.now(timezone.utc)
        context = await self.evaluate(current)
        calendar = context.get("calendar")
        calendar_ok = isinstance(calendar, dict) and isinstance(calendar.get("recording"), bool)
        local = shanghai_now(current)
        today = shanghai_date(current)
        current_ts = current.timestamp()
        changed = False
        if self.state.report_date != today:
            self.state.report_date = today
            self.state.report_done = set()
            self._report_retry_after = 0.0
            changed = True
        if self.state.reminder_date != today:
            self.state.reminder_date = today
            self.state.reminder_done = set()
            self._reminder_retry_after = 0.0
            changed = True

        if (
            calendar_ok
            and calendar["recording"]
            and local.hour >= 21
            and current_ts >= self._report_retry_after
        ):
            targets = self.management_sessions()
            pending = [x for x in targets if x not in self.state.report_done]
            if not targets:
                logger.warning("hospital service daily report skipped: no management session")
                self._report_retry_after = current_ts + 300
            elif pending:
                body = f"当前累计待安排维修需求：{self.state.demand_count} 人"
                accepted = await self._send_management(body, pending)
                if accepted:
                    self.state.report_done.update(accepted)
                    changed = True
                if any(x not in self.state.report_done for x in targets):
                    self._report_retry_after = current_ts + 300
                else:
                    self._report_retry_after = 0.0

        if (
            calendar_ok
            and calendar.get("source") == "FALLBACK"
            and local.hour >= 9
            and current_ts >= self._reminder_retry_after
        ):
            window = holiday_reminder_window(str(calendar.get("startDate") or ""))
            if window and window[0] <= today <= window[1]:
                targets = self.management_sessions()
                pending = [x for x in targets if x not in self.state.reminder_done]
                if not targets:
                    logger.warning("hospital service opening reminder skipped: no management session")
                    self._reminder_retry_after = current_ts + 300
                elif pending:
                    body = (
                        "【开学时间提醒】本学期开学时间尚未设置或已失效，"
                        "请管理员前往 https://pczafu.cn/admin/settings 设置开学时间。"
                    )
                    accepted = await self._send_management(body, pending)
                    if accepted:
                        self.state.reminder_done.update(accepted)
                        changed = True
                    if any(x not in self.state.reminder_done for x in targets):
                        self._reminder_retry_after = current_ts + 300
                    else:
                        self._reminder_retry_after = 0.0
        if changed:
            self._save()

    async def background(self):
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("hospital service loop failed: %s", type(exc).__name__)
            await asyncio.sleep(30)
