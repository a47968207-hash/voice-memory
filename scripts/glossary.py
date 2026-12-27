"""姓名始终从声纹库取得。词典仅保存分组、术语和纠错规则。"""
from __future__ import annotations

DEFAULT_GROUPS = ["工作相关", "生活相关", "学习相关"]


def names(voiceprints: dict) -> list[str]:
    return sorted(
        name for name, record in (voiceprints.get("speakers") or {}).items()
        if name and name != "我" and "（我）" not in name
        and (record.get("centroid") or record.get("prototypes"))
    )


def build(config: dict, voiceprints: dict, *, strict: bool = False) -> dict:
    people = names(voiceprints)
    groups = config.get("groups", DEFAULT_GROUPS)
    if not isinstance(groups, list) or not groups or any(
        not isinstance(g, str) or not g.strip() or len(g) > 32 for g in groups
    ):
        raise ValueError("请填写 1 至 32 个字符的分组名称，至少保留一个分组")
    groups = [g.strip() for g in groups]
    if len(set(groups)) != len(groups):
        raise ValueError("分组名称不能重复")
    previous = set(config.get("people") or [])
    terms = list(dict.fromkeys(t.strip() for t in config.get("terms", []) if t.strip()))
    if strict and (set(terms) & set(people) or set(config.get("people") or []) - set(people)):
        raise ValueError("姓名只能来自已登记的声纹，请刷新词典")
    terms = [t for t in terms if t not in people and (strict or t not in previous)]
    result = {"groups": groups, "terms": terms, "people": people,
              "replacements": config.get("replacements") or {}}
    for field, values in (("person_groups", people), ("term_groups", terms)):
        labels = config.get(field) or {}
        if not isinstance(labels, dict) or (strict and (set(labels) - set(values))):
            raise ValueError("分组内容已变化，请刷新词典")
        result[field] = {}
        for value in values:
            group = labels.get(value, groups[0])
            if group not in groups:
                raise ValueError("请先为词条选择有效分组")
            result[field][value] = group
    return result


def prompt_words(glossary: dict, event: dict, title_terms: list[str]):
    people = glossary.get("people") or []
    guests = event.get("participants") or []
    attendees = [p for p in guests if p in people] if len(guests) <= 12 else []
    tokens = [s for s in title_terms if s not in guests or s in people]
    words = list(dict.fromkeys(attendees + tokens + people + glossary["terms"]))
    return attendees, words[:60]


def canonical_name(name: str, speakers: dict) -> str:
    """把本人简称和已登记姓名映射到原档案，避免重复注册。"""
    import unicodedata

    def key(value):
        return "".join(unicodedata.normalize("NFKC", value).casefold().split())

    name = name.strip()
    value = key(name)
    if not value or len(name) > 32 or any(ord(c) < 32 or c in "*[]\\|<>/" for c in name):
        raise ValueError("请检查姓名，最多可输入 32 个字符")
    for full in speakers:
        if full == "我" or "（我）" in full:
            if value in {"我", "本人", "我自己", "自己", key(full), key(full.replace("（我）", ""))}:
                return full
    if value in {"本人", "我自己", "自己"}:
        return "我"
    if name in speakers:
        return name
    for full in speakers:
        if key(full) == value:
            return full
    if "(我)" in value and any(n == "我" or "（我）" in n for n in speakers):
        raise ValueError("已登记本人声纹，请直接选择本人")
    return name
