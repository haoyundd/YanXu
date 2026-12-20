"""从任务说明中提取可唯一归属的章节必引来源，无法确定的语句留给审阅者。"""

from collections import defaultdict
from pathlib import PurePosixPath
import re
from unicodedata import normalize


_NUMBER = r"[0-9〇零一二三四五六七八九十百两]+"
_CHAPTER = re.compile(rf"^第{_NUMBER}章[.、:—-]*(.*)$")
_MANDATE = re.compile(r"^(?:本章|该章|正文)?(?:必须|务必|须|需要|需|应当)(?:同时)?引用:?(.+)$")
_SELF_TITLE = re.compile(r"^(?:欢迎阅读|您正在阅读|本(?:书|报告|手册)(?:名为|题为)?)《([^《》]+)》")
_JOIN = re.compile(r"(《[^《》]+》|或者|以及|或|和|与|及|、|,)")


class SourceGap(ValueError):
    """当前章节尚缺的原件。保留任选或全选关系，供宿主定向补查和用户确认。"""

    def __init__(self, gaps):
        self.chapter_id = gaps[0]["target"]
        self.files = {name for gap in gaps for name in gap["missing"]}
        missing = "；".join("、".join(gap["missing"]) + ("（任选一份）" if gap["mode"] == "any_of" else "")
                           for gap in gaps)
        super().__init__(f"章节 {self.chapter_id} 尚缺以下材料的直接支持：{missing}。")


def _compact(text):
    """只归一化比对文本，输出保留任务登记的原始文件名和章节编号。"""
    return "".join(normalize("NFKC", text).casefold().split())


def _aliases(corpus):
    """用文件名和书名自称建立别名表，普通正文提及的其他文献不算文件别名。"""
    aliases = defaultdict(set)
    for source in corpus["sources"]:
        if source.get("role") != "reference":
            continue
        name = source["name"]
        path = PurePosixPath(_compact(name).replace("\\", "/"))
        for key in (str(path), path.name, path.stem):
            aliases[key].add(name)
        # 只允许唯一的中文尾名作简称，保留所有同尾名候选以便拒绝歧义。
        stem = re.sub(r"(?:\((?:节选|摘录)\)|节选|摘录)$", "", path.stem)
        for i in range(len(stem) - 2):
            if re.fullmatch(r"[\u3400-\u9fff]+", stem[i:]):
                aliases[stem[i:]].add(name)
        # 封面或前言可以说明本书原名，尤其适用于原件文件名与书名使用不同语言。
        for index, block in enumerate(source.get("blocks", [])[:20]):
            cover = block.get("paragraph_style") == "Title" or index == 0 and len(block["text"].splitlines()) == 1
            for line in block["text"].splitlines():
                if "《" not in line:
                    continue
                text = _compact(line)
                title = _SELF_TITLE.match(text)
                if not title and cover:
                    title = re.fullmatch(r"《([^《》]+)》", text)
                if title:
                    aliases[title[1]].add(name)
                    aliases[title[1].split(":", 1)[0]].add(name)
    return aliases


def _resolve_source(label, aliases):
    """只接受唯一指向上传原件的文件名、简称或原文自称。"""
    label = re.sub(r"^《([^《》]+)》(文献)?$", r"\1\2", label)
    choices = aliases.get(label, set()) | aliases.get(label.removesuffix("文献"), set())
    return next(iter(choices)) if len(choices) == 1 else None


class CitationLabels:
    """清理生成草稿内重复的来源标签，正式引文仍由导出器按原件坐标生成。"""

    def __init__(self, corpus, *, resolve_id=None):
        """共享章节必引文件的消歧规则，不用猜测中文书名对应的文件。"""
        self.resolve_id = resolve_id
        sources = [source for source in corpus["sources"] if source.get("role") == "reference" and source.get("name")]
        self.aliases = _aliases({"sources": sources})
        self.owners = {block["block_id"]: source["name"] for source in sources for block in source["blocks"]}

    def clean_draft(self, paragraph):
        """只处理已绑定同一来源的生成片段。保留科学区间、无引文文字、歧义标签及旧版重叠引文。"""
        body = paragraph["text"]
        if "[" not in body:
            return
        parts, offsets, cursor, removed = [], [], 0, 0
        for cite in paragraph["citations"]:
            start, text = cite["start"], cite["text"]
            if start < cursor or not body.startswith(text, start):
                return
            selected = {self.owners.get(eid) for eid in cite["evidence_ids"]}

            def replace(match):
                """合并标注中的每个来源都必须与片段证据一致，否则整条保留。"""
                for entry in re.split("[；;]", match[1]):
                    if self.resolve_id and re.fullmatch(r"D\d+:[\w:.-]+", entry.strip()):
                        if self.resolve_id(entry.strip()) in cite["evidence_ids"]:
                            continue
                        return match[0]
                    label, _, location = _compact(entry).partition(",")
                    name = _resolve_source(label, self.aliases)
                    if not location or not name or name not in selected:
                        return match[0]
                return ""

            clean = re.sub(r"\[([^\[\]\n]+)\]", replace, text)
            if not clean.strip():
                return
            parts.extend((body[cursor:start], clean))
            offsets.append((cite, start - removed, clean))
            removed += len(text) - len(clean)
            cursor = start + len(text)
        if removed:
            paragraph["text"] = "".join(parts) + body[cursor:]
            for cite, start, text in offsets:
                cite.update(start=start, text=text)


def _rule(sentence, chapter_id, aliases):
    """把单一并列或选择关系编译为契约。混合逻辑或任一名称不明时不做部分推断。"""
    match = _MANDATE.match(sentence.lstrip("-•"))
    if not match:
        return None
    names, _, tail = match[1].partition("中的")
    if re.search("中的|可选|任选|择一|若无|如无|也可|或", tail):
        return None
    # 书名号内的“和”“与”等属于题名，不能拆成两个来源。
    labels, modes = [""], set()
    for part in _JOIN.split(names):
        if part and not part.startswith("《") and _JOIN.fullmatch(part):
            modes.add("any_of" if part in {"或", "或者"} else "all_of")
            labels.append("")
        else:
            labels[-1] += part
    if (len(modes) > 1 or (len(labels) > 1 and names in aliases)
            or ("同时引用" in sentence and "any_of" in modes)):
        return None
    sources = []
    for label in labels:
        name = _resolve_source(label, aliases)
        if name is None:
            return None
        if name not in sources:
            sources.append(name)
    return {"chapter_id": chapter_id, "mode": next(iter(modes), "all_of"), "sources": sources}


def _chapter_lines(blocks, chapters):
    """按明确标题关联需求原文。标题不唯一时不推断，不跨章节继承要求。"""
    titles = defaultdict(list)
    for chapter in chapters or ():
        title = _CHAPTER.sub(r"\1", _compact(chapter["title"])).rstrip(":")
        if title:
            titles[title].append(chapter["chapter_id"])
    chapter_id = None
    for block in blocks:
        for raw in block["text"].splitlines():
            line = _compact(raw)
            heading = _CHAPTER.match(line)
            if heading or block.get("paragraph_style", "").startswith(("Heading", "Title")):
                ids = titles.get((heading[1] if heading else line).rstrip(":"), [])
                chapter_id = ids[0] if len(ids) == 1 else None
            elif re.match(rf"^(?:{_NUMBER}、|#|(?:示例|例如|举例):)", line):
                chapter_id = None
            elif chapter_id:
                yield chapter_id, raw


def chapter_focus(corpus, chapters):
    """用用户写明的方法、指标和比较目标补充检索词。必引清单已经控制选材，不用书名反复搜到目录。"""
    focus = defaultdict(list)
    for source in corpus["sources"]:
        if source.get("role") != "requirements":
            continue
        for cid, line in _chapter_lines(source["blocks"], chapters):
            for sentence in re.split(r"[。；;!?！？]", line):
                if sentence.strip() and not _MANDATE.match(_compact(sentence).lstrip("-•")):
                    focus[cid].append(sentence)
    return {cid: " ".join(parts)[:500] for cid, parts in focus.items()}


def chapter_source_rules(corpus, chapters):
    """从全部需求块中提取实际章节的必引来源，不假定章序与内部编号相同。"""
    requirements = [source for source in corpus["sources"] if source.get("role") == "requirements"]
    if not chapters or not requirements:
        return []
    aliases = _aliases(corpus)
    rules = []
    for source in requirements:
        for chapter_id, line in _chapter_lines(source["blocks"], chapters):
            for sentence in re.split(r"[。;!?]", _compact(line)):
                rule = _rule(sentence, chapter_id, aliases)
                if rule and rule not in rules:
                    rules.append(rule)
    return rules


def source_gaps(rules, chapter_id, cited):
    """返回本章需要补查的实际文件名，任选组已满足时不再要求其余文件。"""
    for rule in rules:
        if rule["chapter_id"] != chapter_id:
            continue
        missing = [name for name in rule["sources"] if name not in cited]
        if missing and (rule["mode"] == "all_of" or len(missing) == len(rule["sources"])):
            mode = "至少一份" if rule["mode"] == "any_of" else "每一份"
            yield {"code": "required_sources", "target": chapter_id,
                   "mode": rule["mode"], "missing": missing,
                   "message": f"请在本章正文中引用下列材料中{mode}直接支持的事实：{'、'.join(missing)}。"}


def chapter_citation_gaps(chapter, rules, names):
    """写作与修订共用正文来源检查，独立审阅仍需判断引文是否实际支持该事实。"""
    cited = {names.get(eid) for p in chapter["paragraphs"] if p["role"] == "body"
             for citation in p["citations"] for eid in citation["evidence_ids"]}
    return list(source_gaps(rules, chapter["chapter_id"], cited))
