import re
from typing import Dict, List, Optional
from loguru import logger
from .matching import Matcher, snapshot


class JobFilter:
    def __init__(self, config: dict):
        self._config = config
        self._matcher = None
        self.min_score = float(config.get("apply", {}).get("min_score", 0) or 0)
        self.config = config.get('filter', {})
        self.search_config = config.get('search', {})
        self.keywords = self.config.get('keywords', {})
        self.salary_range = self.config.get('salary_range', {})
        self.experience = self.config.get('experience', {})
        self.education = self.config.get('education', [])
        self.blacklist = self.config.get('blacklist', {})
        self.target_city = self.search_config.get('city_name', '北京')

    def _normalized_text(self, value: str) -> str:
        return re.sub(r'[^0-9a-zA-Z\u4e00-\u9fff]+', '', str(value or '').lower())

    def _split_fuzzy_parts(self, value: str) -> List[str]:
        raw = str(value or '').strip().lower()
        if not raw:
            return []

        parts = re.split(r'[\s,，;；/、|｜·\-—_()（）\[\]【】]+', raw)
        normalized_parts = []
        seen = set()
        for part in parts:
            normalized = self._normalized_text(part)
            if not normalized:
                continue
            if len(normalized) == 1 and normalized not in {'c', 'p', 'o', 'v'}:
                continue
            if normalized in seen:
                continue
            seen.add(normalized)
            normalized_parts.append(normalized)
        return normalized_parts

    def _contains_fuzzy_keyword(self, text: str, keyword: str) -> bool:
        text_norm = self._normalized_text(text)
        keyword_norm = self._normalized_text(keyword)
        if not text_norm or not keyword_norm:
            return False

        if keyword_norm in text_norm or text_norm in keyword_norm:
            return True

        keyword_parts = self._split_fuzzy_parts(keyword)
        text_parts = self._split_fuzzy_parts(text)

        if keyword_parts and any(part in text_norm for part in keyword_parts):
            return True

        if text_parts and any(part in keyword_norm for part in text_parts):
            return True

        if keyword_parts and text_parts:
            if all(any(kp in tp or tp in kp for tp in text_parts) for kp in keyword_parts):
                return True

        chinese_chunks = re.findall(r'[\u4e00-\u9fff]{2,}', str(keyword or '').lower())
        if chinese_chunks and all(self._normalized_text(chunk) in text_norm for chunk in chinese_chunks):
            return True

        return False

    def _keyword_candidates(self, raw_keywords=None) -> List[str]:
        if raw_keywords is None:
            raw_keywords = self.search_config.get('keywords', '')
        if isinstance(raw_keywords, list):
            values = [str(item or '').strip() for item in raw_keywords]
        else:
            values = re.split(r'[\n,，、;；]+', str(raw_keywords or ''))
        return [item for item in (value.strip() for value in values) if item]

    def _title_matches_target(self, title: str) -> bool:
        if not self._normalized_text(title):
            return False

        # The active search box contains one term at a time. Match against
        # the same complete preset as the score, including on a resumed page.
        candidates = self._keyword_candidates(self.search_config.get("match_keywords"))
        if not candidates:
            return True

        for keyword in candidates:
            if self._contains_fuzzy_keyword(title, keyword):
                return True

        return False

    def parse_salary(self, salary_text: str) -> tuple:
        if not salary_text:
            return 0, 0
        salary_text = salary_text.replace('·', '.').replace('K', 'k').upper()
        patterns = [
            r'(\d+)-(\d+)K',
            r'(\d+)-(\d+)k',
            r'(\d+)K-(\d+)K',
            r'(\d+)k-(\d+)k',
            r'(\d+)-(\d+)万',
            r'(\d+)万-(\d+)万',
        ]
        for pattern in patterns:
            match = re.search(pattern, salary_text)
            if match:
                min_sal = int(match.group(1))
                max_sal = int(match.group(2))
                if '万' in salary_text:
                    min_sal *= 10
                    max_sal *= 10
                return min_sal, max_sal
        return 0, 0

    def parse_experience(self, exp_text: str) -> tuple:
        if not exp_text:
            return 0, 99
        match = re.search(r'(\d+)-(\d+)年', exp_text)
        if match:
            return int(match.group(1)), int(match.group(2))
        if '不限' in exp_text or '应届' in exp_text:
            return 0, 99
        match = re.search(r'(\d+)年以上', exp_text)
        if match:
            return int(match.group(1)), 99
        match = re.search(r'(\d+)年以内', exp_text)
        if match:
            return 0, int(match.group(1))
        return 0, 99

    def evaluate(self, job: Dict) -> dict:
        if self._matcher is None:
            self._matcher = Matcher(self._config)
        return self._matcher.evaluate(job, self)

    def calculate_score(self, job: Dict) -> float:
        return self.evaluate(job)["score"]

    def score_job(self, job: Dict):
        job["match_input"] = snapshot(job, self.search_config)
        job["match_result"] = self.evaluate({**job, **job["match_input"]})
        job["score"] = job["match_result"]["score"]

    def is_valid_job(self, job: Dict) -> tuple:
        title = job.get('title', '')
        company = job.get('company', '')
        description = job.get('description', '')
        location = job.get('location', '')
        education = job.get('education', '')
        experience = job.get('experience', '')
        combined_text = f"{title} {company} {description}".lower()

        if self.target_city and not location:
            return False, f"缺少地点信息 (目标: {self.target_city})"

        if self.target_city and location:
            target_city_lower = self.target_city.lower()
            location_lower = location.lower()
            if target_city_lower not in location_lower:
                return False, f"城市不符合: {location} (目标: {self.target_city})"

        if not self._title_matches_target(title):
            return False, f"岗位名称不匹配目标关键词: {title}"

        exclude = self.keywords.get('exclude', [])
        for kw in exclude:
            if self._contains_fuzzy_keyword(combined_text, kw):
                return False, f"包含排除关键词: {kw}"
        salary_min, salary_max = self.parse_salary(job.get('salary', ''))
        config_min = self.salary_range.get('min', 0)
        config_max = self.salary_range.get('max', 999)
        if config_min > 0 and salary_max <= 0:
            return False, f"缺少薪资信息 (最低期望: {config_min}K)"
        if salary_max > 0:
            if salary_max < config_min:
                return False, f"薪资范围不符合: {job.get('salary')} (最高{salary_max}K < 最低期望{config_min}K)"
            if config_max > 0 and salary_min > config_max:
                return False, f"薪资范围超出上限: {job.get('salary')}"

        blacklisted_companies = self.blacklist.get('companies', [])
        for blacklisted in blacklisted_companies:
            if self._contains_fuzzy_keyword(company, blacklisted):
                return False, f"公司在黑名单中: {company}"
        blacklisted_titles = self.blacklist.get('titles', [])
        for blacklisted in blacklisted_titles:
            if self._contains_fuzzy_keyword(title, blacklisted):
                return False, f"职位标题在黑名单中: {title}"
        return True, "符合条件"

    def filter_jobs(self, jobs: List[Dict]) -> List[Dict]:
        filtered = []
        for job in jobs:
            is_valid, reason = self.is_valid_job(job)
            if is_valid:
                self.score_job(job)
                if job["score"] >= self.min_score:
                    filtered.append(job)
                    continue
                reason = f"匹配分低于最低要求 ({job['score']} < {self.min_score})"
            logger.debug(f"职位被过滤: {job.get('title')} - {reason}")
        filtered.sort(key=lambda x: x.get('score', 0), reverse=True)
        logger.info(f"筛选完成: {len(jobs)} -> {len(filtered)} 个职位")
        return filtered

    def rank_jobs(self, jobs: List[Dict]) -> List[Dict]:
        for job in jobs:
            if 'score' not in job:
                self.score_job(job)
        return sorted(jobs, key=lambda x: x.get('score', 0), reverse=True)
