"""声纹档案的职能、备注与本机建议。只将已确认的职能用于索引。"""
import re

_TITLE = re.compile(
    r"[\w·/ -]{0,24}(?:经理|负责人|工程师|设计师|分析师|架构师|研究员|开发者|"
    r"主管|总监|组长|助理|专员|顾问|老师|教师|教授|医生|护士|治疗师|康复师|"
    r"教练|律师|会计|运营|产品|研发|测试|前端|后端|开发|主持人|协调人|组织者|发起人|志愿者)"
)
_INTRO = re.compile(
    r"(?:^|[。！？；，,!\n])\s*(?:由)?我(?:这边)?(?:现在|目前)?(?:主要)?(?:来)?"
    r"(是|担任|负责)([^，,。！？；;!?、\n]{2,24})(?=$|[，,。！；;!\n])"
)


def suggest(texts=(), topic="", day="", origin="会话登记"):
    """仅从同一位说话人的明确自述提取建议，不从姓名、声线或会议主题推测岗位。"""
    titles, duties = set(), set()
    for text in texts:
        for verb, phrase in _INTRO.findall(str(text or "")):
            phrase = phrase.strip()
            if verb != "负责":
                phrase = re.sub(r"^(?:一名|一个|个)", "", phrase)
            if re.search(r"^(?:这次|临时|帮|不|的|让|给|把|去|联系)|不是|以前|曾经|如果|可能|应该|还是|或者|[吗呢吧]", phrase):
                continue
            if verb == "负责":
                if re.fullmatch(r"[\w /-]{2,16}", phrase) and not phrase.endswith(("的", "了")):
                    duties.add("负责" + phrase)
            elif _TITLE.fullmatch(phrase):
                titles.add(phrase)
    duty = next(iter(duties)) if len(duties) == 1 else ""
    role = duty if not titles else ""
    if len(titles) == 1:
        role = next(iter(titles))
    subject = " ".join(str(topic or "").split())[:100]
    date = str(day or "")[:10]
    parts = []
    if duty and role != duty:
        parts.append(duty)
    if subject:
        parts.append(f"参与「{subject}」讨论")
    if not parts and origin:
        parts.append(f"{date} · {origin}" if re.fullmatch(r"\d{4}-\d\d-\d\d", date) else origin)
    return {"role": role, "remark": "，".join(parts)}


def _legacy(entry):
    tag = str(entry.get("tag") or "").strip()
    first, sep, rest = tag.partition(" · ")
    if tag and (_TITLE.fullmatch(first) or first.startswith("负责")):
        return {"role": first, "remark": rest.strip() if sep else ""}
    return {"role": "", "remark": tag}


def fields(entry, suggestion=None):
    old = _legacy(entry)
    draft = entry.get("profile_draft", suggestion) or {}
    result = {}
    pending = False
    for key in ("role", "remark"):
        if key in entry:
            result[key] = entry[key]
        elif old[key]:
            result[key] = old[key]
        else:
            result[key] = draft.get(key, "")
            pending |= bool(result[key])
    return {**result, "profile_pending": pending}


def update(entry, *, role=None, remark=None, suggestion=None):
    """显式保存的空值也保留，后续补充样本时不重复生成。"""
    if suggestion is not None:
        entry["profile_draft"] = {k: v for k, v in suggestion.items() if v}
    if role is None and remark is None:
        return
    previous = _legacy(entry)
    changes = {}
    for key, value, limit, label in (("role", role, 64, "角色职能"), ("remark", remark, 500, "备注")):
        if value is not None:
            text = str(value).strip()
            if len(text) > limit:
                raise ValueError(f"{label}最多填写 {limit} 个字符")
            if key == "role" and ("\n" in text or "\r" in text):
                raise ValueError("角色职能请写在一行内")
            changes[key] = text
        elif key not in entry and previous[key]:
            changes[key] = previous[key]
    entry.update(changes)
    entry["tag"] = entry.get("role", "")
    draft = entry.get("profile_draft", {})
    for key in changes:
        draft.pop(key, None)
    if not draft:
        entry.pop("profile_draft", None)


def index_role(entry):
    if "role" in entry:
        return entry["role"]
    return _legacy(entry)["role"]
