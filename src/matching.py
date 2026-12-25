"""Evidence-based local job ranking. Never persist or return resume excerpts."""
import re
from difflib import SequenceMatcher
from pathlib import Path
from .resume_text import read_resume


SKILLS = (
    "AI|人工智能", "大模型|LLM|大语言模型", "智能体|Agent|Agents", "RAG|检索增强生成",
    "提示词|Prompt", "机器学习|ML", "深度学习", "自然语言处理|NLP", "计算机视觉|CV",
    "知识库", "多模态", "数据分析", "数据挖掘", "算法", "推荐系统", "搜索", "广告",
    "SQL", "Python", "Java", "Go|Golang", "React", "Vue", "TypeScript", "Figma", "Axure",
    "产品设计", "交互设计", "用户研究|用户调研", "需求分析", "原型", "用户增长|增长",
    "商业化", "A/B测试|AB测试", "产品规划", "产品运营", "数据产品", "项目管理",
    "SaaS", "B端|ToB|企业端", "C端|ToC|消费端", "出海|海外", "英语|英文",
)
INDUSTRIES = (
    "医疗|健康|医药", "金融|银行|证券", "保险", "电商|电子商务", "教育", "零售", "汽车|车载",
    "游戏", "物流|供应链", "制造|工业", "硬件", "机器人", "旅游|酒旅", "本地生活|O2O",
    "社交", "短视频", "法律|法务", "安全", "地产", "能源", "通信|电信", "招聘|人力资源",
)
LEVELS = ("实习|应届|校招", "初级|助理", "高级|资深", "专家|架构师", "负责人|总监|主管|团队管理|带团队")
PROJECT = re.compile(r"项目|负责|主导|参与|设计|开发|搭建|落地|上线|交付|实现|优化|推进|从0到1|研发")


def normalize(value):
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]", "", str(value or "").lower())


def concepts(text, groups):
    found = set()
    for group in groups:
        for word in group.split("|"):
            pattern = re.escape(word)
            if word.isascii():
                pattern = r"(?<![a-z])" + pattern + r"(?![a-z])"
            if re.search(pattern, text, flags=re.I):
                found.add(group.split("|")[0])
                break
    return found


def phrase_proximity(term, title):
    # A qualifier can split a bilingual search phrase, e.g. AI软件产品 vs AI产品.
    if term in title:
        return 1.0
    chunks = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", term)
    if len(chunks) < 2 or len(chunks) > 5:
        return 0.0
    start = title.find(chunks[0])
    if start < 0:
        return 0.0
    end = start + len(chunks[0])
    for part in chunks[1:]:
        index = title.find(part, end)
        if index < 0 or index - end > 6:
            return 0.0
        end = index + len(part)
    return len(term) / (end - start)


def named(items):
    return "、".join(re.sub(r"^ai", "AI", item) for item in sorted(items)[:5])


def snapshot(job, search):
    return {
        "keywords": search.get("match_keywords") or search.get("keywords", ""),
        **{key: str(job.get(key) or "")[:size] for key, size in (
            ("description", 12000), ("tags", 600), ("industry", 120), ("experience", 80), ("education", 80)
        )},
    }


def duty_terms(text):
    # Cover domain-specific responsibilities beyond the fixed skill vocabulary.
    text = re.sub(r"岗位职责|工作职责|职位描述|任职要求|岗位要求|工作内容|工作经验|优先考虑|负责|具有|熟悉|具备|相关|以上|能力", " ", text)
    result = set()
    for phrase in re.findall(r"[\u4e00-\u9fff]{3,}|[a-zA-Z][a-zA-Z0-9+#]{2,}", text.lower()):
        if phrase.isascii():
            if phrase not in {"and", "for", "the", "with", "experience", "you", "our", "are"}:
                result.add(phrase)
        else:
            result.update(phrase[i:i+3] for i in range(len(phrase) - 2))
    return result


class Matcher:
    def __init__(self, config):
        path = config.get("apply", {}).get("resume_file")
        self.uploaded = bool(path)
        text = read_resume(str(Path(__file__).resolve().parents[1] / path)) if path else ""
        self.resume = normalize(text)
        self.skills = concepts(text, SKILLS)
        self.domains = concepts(text, INDUSTRIES)
        self.levels = concepts(text, LEVELS)
        projects = "\n".join(s for s in re.split(r"[。；\n]", text) if PROJECT.search(s))
        self.project_terms = duty_terms(projects)
        self.project_skills = concepts(projects, SKILLS)
        years = re.findall(r"(?<!\d)(\d{1,2})\s*年(?:以上|\+)?(?:的)?(?:工作|从业|相关工作)经验", text)
        self.years = max(map(int, years), default=None)

    def evaluate(self, job, rules):
        title = normalize(job.get("title"))
        jd = str(job.get("description") or "").strip()
        text = " ".join(str(job.get(k) or "") for k in ("title", "description", "industry", "tags"))
        terms = set(filter(None, map(normalize, rules._keyword_candidates(job.get("keywords")))))
        # Reward exact phrases, coverage of multiple search terms and proximity to the target title.
        hits = {t for t in terms if t in title}
        similarity = max((SequenceMatcher(None, t, title).ratio() for t in terms), default=0)
        factors, gaps = [], []

        def add(label, weight, coverage, reason):
            factors.append((label, weight, coverage, reason))

        if terms:
            proximity = 1 if hits else max(phrase_proximity(t, title) for t in terms)
            ratio = .45 * proximity + .30 * len(hits) / len(terms) + .25 * similarity
            reason = "命中" + named(hits) if hits else "搜索词分散在职位名称中" if proximity else "仅部分文字相近"
            add("岗位方向", 36, ratio, reason)
            if not hits:
                gaps.append("职位名称未直接命中搜索词，请核对职责。")
        full_text = normalize(text + " " + (job.get("company") or ""))
        for key, label, weight in (("required", "核心词", 16), ("preferred", "优先词", 10)):
            words = set(filter(None, map(normalize, rules.keywords.get(key, []))))
            if words:
                matched = {w for w in words if w in full_text}
                add(label, weight, len(matched) / len(words), named(matched) or "尚未命中")
                if words - matched:
                    gaps.append(label + "未见于岗位信息：" + named(words - matched))
        if not self.resume:
            gaps.append("简历未读到文字，请更换为文字版 PDF 或 DOCX。" if self.uploaded else
                        "上传简历后，可对照技能、项目和行业经历。")
        else:
            skills = concepts(text, SKILLS)
            domains = concepts(text, INDUSTRIES)
            levels = concepts(str(job.get("title") or ""), LEVELS)
            for label, weight, needed, known in (
                ("技能与方向", 26, skills, self.skills), ("行业背景", 10, domains, self.domains),
                ("职级", 9, levels, self.levels),
            ):
                if needed:
                    shared = needed & known
                    add(label, weight, len(shared) / len(needed), named(shared) or "简历中未识别到")
                    if needed - shared:
                        gaps.append(label + "待核实：" + named(needed - shared))
            duties = duty_terms(jd)
            shared = duties & self.project_terms
            evidence = skills & self.project_skills
            if skills or duties:
                ratios = []
                if skills:
                    ratios.append(len(evidence) / len(skills))
                if duties:
                    ratios.append(len(shared) / len(duties))
                reason = named(evidence) or ("项目中有相同职责用语" if shared else "未识别到相关项目")
                add("项目经历", 18, sum(ratios) / len(ratios), reason)
                if not evidence and not shared:
                    gaps.append("请核对简历中是否有相关项目成果。")
            if not (skills or domains or levels or duties):
                gaps.append("当前岗位信息不足以核对简历，请补充具体要求。")
        low, high = rules.parse_salary(job.get("salary", ""))
        lo, hi = (rules.salary_range.get(k, 0) for k in ("min", "max"))
        if lo or hi:
            if high:
                overlap = max(0, min(high, hi or high) - max(low, lo) + 1)
                add("薪资", 10, overlap / (high - low + 1) if high >= low else 0,
                    "符合期望范围" if overlap == high - low + 1 else "部分或全部超出期望")
                if overlap < high - low + 1:
                    gaps.append("请核对可接受的薪资范围。")
            else:
                gaps.append("岗位薪资待确认。")
        exp = str(job.get("experience") or "")
        if not exp:
            match = re.search(r"\d+(?:[-~至]\d+)?\s*年(?:以上|以内|及以上|\+)?(?:相关)?(?:工作|从业|开发|产品)?经验", jd)
            exp = match[0] if match else ""
        if exp and "不限" not in exp and "年" in exp:
            years = list(map(int, re.findall(r"\d+", exp)))
            if years:
                minimum = 0 if "以内" in exp else years[0]
                maximum = years[0] if "以内" in exp else years[1] if len(years) > 1 else 99
                start, end = (rules.experience.get(k, 0) for k in ("min", "max"))
                if self.years is not None or start or 0 < end < 30:
                    ok = (minimum <= self.years <= maximum if self.years is not None else
                          minimum <= (end or 99) and maximum >= start)
                    add("经验年限", 10, int(ok), "符合年限" if ok else "与要求有差异")
                    if not ok:
                        gaps.append("岗位年限要求与简历或偏好有差异。")
                else:
                    gaps.append("请核对岗位要求的经验年限。")
        if not jd:
            gaps.append("缺少职位描述，补充后可核对具体职责。")
        compared = any(label in {"技能与方向", "项目经历", "行业背景", "职级"} for label, *_ in factors)
        ceiling = 100 if compared and jd else 85 if compared else 75
        total = sum(w for _, w, _, _ in factors) or 1
        # Allocate earned and missing points separately in tenths. Each bar stays
        # within its limit and both column totals agree with the displayed score.
        earned = missing = 0.0
        parts = []
        for label, weight, coverage, reason in factors:
            size = ceiling * weight / total
            points = round(earned + size * coverage, 1) - round(earned, 1)
            gap = round(missing + size * (1 - coverage), 1) - round(missing, 1)
            earned += size * coverage
            missing += size * (1 - coverage)
            parts.append(dict(label=label, points=round(points, 1), limit=round(points + gap, 1), reason=reason))
        score = round(earned, 1)
        if parts:
            residue = round(ceiling - sum(p["limit"] for p in parts), 1)
            widest = max(parts, key=lambda p: p["limit"] - p["points"])
            widest["limit"] = round(widest["limit"] + residue, 1)
        return dict(score=score, ceiling=ceiling, parts=parts, gaps=gaps, has_jd=bool(jd),
                    has_resume=bool(self.resume), threshold=rules.min_score)
