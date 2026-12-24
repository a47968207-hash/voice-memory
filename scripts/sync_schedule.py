#!/usr/bin/env python3
"""
工作日程同步与离线缓存器 (sync_schedule.py)

设计目标：
1. 在线环境：按 config/settings.json 的 `calendar_matching.provider_commands`（或环境变量 `CALENDAR_PROVIDER_CMD`）
   调用外部日历/办公日程 CLI 拉取指定日期日程，按天缓存进 config/schedule_cache/YYYY-MM-DD.json，
   并将小型会议（<=12 人）参会人真名自动补充进 config/hotwords.json。
2. 离线环境（如晚间在家断内网跑批处理）：不报错崩溃，自动读取白天缓存好的当日日程；
   若当日无缓存，返回 offline_no_cache 标记，待下次连网自动回填会议标题。
3. 支持 --inject-json 手动注入标准日程 JSON（方便无外部日历 CLI 时直接对接系统快捷指令或本地测试）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

SH_TZ = ZoneInfo("Asia/Shanghai")
VAULT_ROOT = Path(os.environ.get("VOICE_MEMORY_HOME", Path(__file__).resolve().parent.parent))
CACHE_DIR = VAULT_ROOT / "config" / "schedule_cache"
HOTWORDS_PATH = VAULT_ROOT / "config" / "hotwords.json"
SETTINGS_PATH = VAULT_ROOT / "config" / "settings.json"


def _parse_dt_str(raw: Any, fallback_date: str) -> Optional[str]:
    """将毫秒时间戳或各类日期字符串统一标准化为 'YYYY-MM-DD HH:MM:SS' (东八区)。"""
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        ts = raw / 1000.0 if raw > 1e11 else float(raw)
        return dt.datetime.fromtimestamp(ts, tz=SH_TZ).strftime("%Y-%m-%d %H:%M:%S")
    s = str(raw).strip()
    if s.isdigit():
        val = int(s)
        ts = val / 1000.0 if val > 1e11 else float(val)
        return dt.datetime.fromtimestamp(ts, tz=SH_TZ).strftime("%Y-%m-%d %H:%M:%S")
    if re.search(r"(Z|[+-]\d{2}:?\d{2})$", s):
        try:
            iso = s.replace("/", "-").replace(" ", "T")
            if iso.endswith("Z"):
                iso = iso[:-1] + "+00:00"
            elif re.search(r"[+-]\d{4}$", iso):
                iso = iso[:-2] + ":" + iso[-2:]
            parsed = dt.datetime.fromisoformat(iso)
            return parsed.astimezone(SH_TZ).strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            pass
    s = s.replace("T", " ").replace("/", "-")
    s = re.sub(r"\.\d+.*$", "", s)
    s = re.sub(r"[+-]\d{2}:?\d{2}$", "", s).strip()
    if re.match(r"^\d{2}:\d{2}(:\d{2})?$", s):
        if len(s) == 5:
            s += ":00"
        return f"{fallback_date} {s}"
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$", s):
        return s + ":00"
    if re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$", s):
        return s
    return None


def _extract_participants(item: Dict[str, Any]) -> List[str]:
    names: List[str] = []
    raw_list = (
        item.get("participants")
        or item.get("participantsList")
        or item.get("conferenceParticipantInfos")
        or item.get("attendees")
        or []
    )
    if isinstance(raw_list, str):
        parts = [x.strip() for x in re.split(r"[,，、;；\s]+", raw_list) if x.strip()]
        raw_list = parts
    for p in raw_list:
        if isinstance(p, str):
            clean = re.sub(r"\(.*?\)|（.*?）", "", p).strip()
            if clean:
                names.append(clean)
        elif isinstance(p, dict):
            cname = p.get("chineseName") or p.get("name") or p.get("userName") or ""
            clean = re.sub(r"\(.*?\)|（.*?）", "", str(cname)).strip()
            if clean:
                names.append(clean)
    for key in ("creatorName", "sponsorName", "hostName", "organizer"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            clean = re.sub(r"\(.*?\)|（.*?）", "", val).strip()
            if clean:
                names.append(clean)
    seen = set()
    deduped = []
    for n in names:
        if n not in seen:
            seen.add(n)
            deduped.append(n)
    return deduped


def _normalize_events(raw_items: List[Dict[str, Any]], fallback_date: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if item.get("status") in (3, "cancelled", "CANCELED"):
            continue
        title = (
            item.get("title")
            or item.get("summary")
            or item.get("subject")
            or item.get("scheduleTitle")
            or ""
        ).strip()
        start_s = _parse_dt_str(
            item.get("startTime") or item.get("start_time") or item.get("beginTime") or item.get("start"),
            fallback_date,
        )
        end_s = _parse_dt_str(
            item.get("endTime") or item.get("end_time") or item.get("finishTime") or item.get("end"),
            fallback_date,
        )
        if not title or not start_s or not end_s:
            continue
        sid = str(
            item.get("scheduleId")
            or item.get("id")
            or item.get("conferenceId")
            or f"{start_s}_{title}"
        )
        room = str(
            item.get("conferenceRoomName")
            or item.get("room")
            or item.get("location")
            or item.get("address")
            or ""
        ).strip()
        url = str(item.get("url") or item.get("pcUrl") or item.get("detailUrl") or "").strip()
        participants = _extract_participants(item)
        events.append(
            {
                "schedule_id": sid,
                "title": title,
                "start_time": start_s,
                "end_time": end_s,
                "participants": participants,
                "room": room,
                "url": url,
                "source": item.get("source") or "calendar",
            }
        )
    events.sort(key=lambda x: x["start_time"])
    return events


def _update_hotwords_from_events(events: List[Dict[str, Any]]) -> None:
    if not HOTWORDS_PATH.exists():
        return
    try:
        data = json.loads(HOTWORDS_PATH.read_text(encoding="utf-8"))
    except Exception:
        return
    people = list(data.get("people") or [])
    people_set = set(people)
    changed = False
    for ev in events:
        title = str(ev.get("title") or "")
        parts = ev.get("participants") or []
        # 外部大课/实操培训及超过 12 人的大型宣讲会不把讲师或大名单自动写入全局熟人热词
        if len(parts) > 12 or re.search(
            r"(学堂|大课|讲座|分享会|专题课|公开课|播客|沙龙|训练营|赋能|宣讲|实操|操作指南|工作坊|Workshop|培训实操|上手教程|操作培训|系统培训)",
            title,
            re.I,
        ):
            continue
        for p in parts:
            if 2 <= len(p) <= 6 and not p.isascii() and p not in people_set:
                people.append(p)
                people_set.add(p)
                changed = True
    if changed:
        data["people"] = people
        data["updated_at"] = dt.datetime.now(SH_TZ).isoformat(timespec="seconds")
        HOTWORDS_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _load_provider_commands() -> List[str]:
    cmds: List[str] = []
    env_cmd = os.environ.get("CALENDAR_PROVIDER_CMD", "").strip()
    if env_cmd:
        cmds.append(env_cmd)
    if SETTINGS_PATH.exists():
        try:
            cfg = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            raw_list = ((cfg.get("calendar_matching") or {}).get("provider_commands")) or []
            if isinstance(raw_list, list):
                for c in raw_list:
                    cs = str(c or "").strip()
                    if cs and cs not in cmds:
                        cmds.append(cs)
        except Exception:
            pass
    return cmds


def _try_fetch_calendar_for_date(date_str: str) -> Optional[List[Dict[str, Any]]]:
    """依次尝试已配置的外部日程 CLI 拉取指定日期日程；离线或未配置时返回 None。"""
    cmd_templates = _load_provider_commands()
    if not cmd_templates:
        return None

    clean_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
    }
    clean_env["NO_PROXY"] = "*"

    for tmpl in cmd_templates:
        rendered = tmpl.format(
            date=date_str,
            start=f"{date_str} 00:00:00",
            end=f"{date_str} 23:59:59",
        )
        try:
            argv = shlex.split(rendered)
        except Exception:
            continue
        if not argv:
            continue
        first_p = Path(argv[0]).expanduser()
        if first_p.suffix == ".py":
            if not first_p.exists():
                continue
            cmd = [sys.executable, str(first_p), *argv[1:]]
        else:
            if ("/" in argv[0] or argv[0].startswith("~")) and not first_p.exists():
                continue
            cmd = [str(first_p) if ("/" in argv[0] or argv[0].startswith("~")) else argv[0], *argv[1:]]

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, env=clean_env)
            if proc.returncode != 0 or not proc.stdout.strip():
                continue
            payload = json.loads(proc.stdout)
            if isinstance(payload, list):
                return _normalize_events(payload, date_str)
            if isinstance(payload, dict) and payload.get("ok") is not False and not payload.get("error"):
                raw_list = (
                    payload.get("items")
                    or payload.get("events")
                    or payload.get("schedules")
                    or payload.get("data")
                    or (payload.get("result") or {}).get("items")
                    or []
                )
                if isinstance(raw_list, dict):
                    raw_list = raw_list.get("items") or raw_list.get("list") or []
                if isinstance(raw_list, list):
                    return _normalize_events(raw_list, date_str)
        except Exception:
            continue

    return None


def get_schedule_for_date(
    date_str: str,
    force_refresh: bool = False,
    prefer_cache_only: bool = False,
) -> Dict[str, Any]:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"{date_str}.json"

    if prefer_cache_only and not force_refresh and cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            cached["status"] = "cached_fast_hit"
            return cached
        except Exception:
            pass

    live_events = _try_fetch_calendar_for_date(date_str)
    if live_events is not None:
        merged = list(live_events)
        if cache_file.exists() and not force_refresh:
            try:
                old = json.loads(cache_file.read_text(encoding="utf-8"))
                existing_ids = {e["schedule_id"] for e in merged}
                for e in old.get("events") or []:
                    if e.get("source") == "manual" and e["schedule_id"] not in existing_ids:
                        merged.append(e)
            except Exception:
                pass
        merged.sort(key=lambda x: x["start_time"])
        record = {
            "date": date_str,
            "synced_at": dt.datetime.now(SH_TZ).isoformat(timespec="seconds"),
            "status": "live_synced",
            "events": merged,
        }
        cache_file.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _update_hotwords_from_events(merged)
        return record

    if cache_file.exists():
        try:
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            cached["status"] = "cached_offline"
            return cached
        except Exception:
            pass

    if not _load_provider_commands():
        return {
            "date": date_str,
            "synced_at": None,
            "status": "unconfigured",
            "events": [],
        }

    return {
        "date": date_str,
        "synced_at": None,
        "status": "offline_no_cache",
        "events": [],
    }


def inject_manual_event(event_obj: Dict[str, Any]) -> Dict[str, Any]:
    """注入单条日程到对应日期缓存（供无外部日历 CLI 时接入本地日历或补充外部会议）。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    start_raw = str(event_obj.get("start_time") or "")
    date_str = start_raw[:10] if len(start_raw) >= 10 else dt.datetime.now(SH_TZ).strftime("%Y-%m-%d")
    norm = _normalize_events([{**event_obj, "source": event_obj.get("source") or "manual"}], date_str)
    if not norm:
        raise ValueError("注入日程缺少必要的 title / start_time / end_time 字段")
    cache_file = CACHE_DIR / f"{date_str}.json"
    existing: List[Dict[str, Any]] = []
    if cache_file.exists():
        try:
            existing = json.loads(cache_file.read_text(encoding="utf-8")).get("events") or []
        except Exception:
            existing = []
    by_id = {e["schedule_id"]: e for e in existing}
    for e in norm:
        by_id[e["schedule_id"]] = e
    merged = sorted(by_id.values(), key=lambda x: x["start_time"])
    record = {
        "date": date_str,
        "synced_at": dt.datetime.now(SH_TZ).isoformat(timespec="seconds"),
        "status": "manual_or_cached",
        "events": merged,
    }
    cache_file.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    _update_hotwords_from_events(merged)
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description="同步或读取工作日程本地缓存")
    parser.add_argument("--date", help="指定日期 YYYY-MM-DD（默认今天）")
    parser.add_argument("--week", action="store_true", help="一次性预缓存本周 7 天日程")
    parser.add_argument("--inject-json", help="手动注入一条日程 JSON 字符串")
    args = parser.parse_args()

    if args.inject_json:
        rec = inject_manual_event(json.loads(args.inject_json))
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0

    today = dt.datetime.now(SH_TZ).date()
    if args.week:
        monday = today - dt.timedelta(days=today.weekday())
        summary = []
        for i in range(7):
            d = (monday + dt.timedelta(days=i)).strftime("%Y-%m-%d")
            rec = get_schedule_for_date(d)
            summary.append({"date": d, "status": rec["status"], "count": len(rec["events"])})
        print(json.dumps({"week_sync": summary}, ensure_ascii=False, indent=2))
        return 0

    target_date = args.date or today.strftime("%Y-%m-%d")
    rec = get_schedule_for_date(target_date)
    print(json.dumps(rec, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
