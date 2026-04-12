import re
from typing import Dict, List, Optional
from loguru import logger


class JobFilter:
    def __init__(self, config: dict):
        self.config = config.get('filter', {})
        self.search_config = config.get('search', {})
        self.keywords = self.config.get('keywords', {})
        self.salary_range = self.config.get('salary_range', {})
        self.experience = self.config.get('experience', {})
        self.education = self.config.get('education', [])
        self.blacklist = self.config.get('blacklist', {})
        self.target_city = self.search_config.get('city_name', '北京')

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

    def calculate_score(self, job: Dict) -> float:
        score = 0.0
        title = job.get('title', '').lower()
        description = job.get('description', '').lower()
        company = job.get('company', '').lower()
        combined_text = f"{title} {description} {company}"
        required = self.keywords.get('required', [])
        preferred = self.keywords.get('preferred', [])
        exclude = self.keywords.get('exclude', [])
        required_score = 0
        for kw in required:
            if kw.lower() in combined_text:
                required_score += 1
        if required:
            score += (required_score / len(required)) * 40
        preferred_score = 0
        for kw in preferred:
            if kw.lower() in combined_text:
                preferred_score += 1
        if preferred:
            score += (preferred_score / len(preferred)) * 30
        for kw in exclude:
            if kw.lower() in combined_text:
                score -= 50
                logger.debug(f"职位包含排除关键词: {kw}")
        salary_min, salary_max = self.parse_salary(job.get('salary', ''))
        config_min = self.salary_range.get('min', 0)
        config_max = self.salary_range.get('max', 999)
        if salary_min >= config_min and salary_max <= config_max:
            score += 20
            if salary_min > config_min:
                score += min(10, (salary_min - config_min) / 2)
        exp_min, exp_max = self.parse_experience(job.get('experience', ''))
        config_exp_min = self.experience.get('min', 0)
        config_exp_max = self.experience.get('max', 99)
        if exp_min >= config_exp_min and exp_max <= config_exp_max:
            score += 10
        return max(0, min(100, score))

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

        required = self.keywords.get('required', [])
        for kw in required:
            kw_lower = kw.lower()
            if kw_lower in combined_text:
                continue
            kw_parts = kw_lower.split()
            if len(kw_parts) > 1:
                if all(part in combined_text for part in kw_parts):
                    continue
            return False, f"缺少必要关键词: {kw}"
        exclude = self.keywords.get('exclude', [])
        for kw in exclude:
            if kw.lower() in combined_text:
                return False, f"包含排除关键词: {kw}"
        salary_min, salary_max = self.parse_salary(job.get('salary', ''))
        config_min = self.salary_range.get('min', 0)
        config_max = self.salary_range.get('max', 999)
        if config_min > 0 and salary_max <= 0:
            return False, f"缺少薪资信息 (最低期望: {config_min}K)"
        if salary_max > 0:
            if salary_max < config_min:
                return False, f"薪资范围不符合: {job.get('salary')} (最高{salary_max}K < 最低期望{config_min}K)"
            if salary_min > config_max:
                return False, f"薪资范围超出上限: {job.get('salary')}"

        allowed_education = [str(item).strip() for item in self.education if str(item).strip()]
        if allowed_education:
            if not education:
                return False, f"缺少学历信息 (要求: {'/'.join(allowed_education)})"
            if not any(item in education for item in allowed_education):
                return False, f"学历不符合: {education} (要求: {'/'.join(allowed_education)})"

        config_exp_min = self.experience.get('min', 0)
        config_exp_max = self.experience.get('max', 99)
        exp_min, exp_max = self.parse_experience(experience)
        if experience:
            if exp_max < config_exp_min or exp_min > config_exp_max:
                return False, f"经验不符合: {experience} (要求: {config_exp_min}-{config_exp_max}年)"
        blacklisted_companies = self.blacklist.get('companies', [])
        for blacklisted in blacklisted_companies:
            if blacklisted.lower() in company.lower():
                return False, f"公司在黑名单中: {company}"
        blacklisted_titles = self.blacklist.get('titles', [])
        for blacklisted in blacklisted_titles:
            if blacklisted.lower() in title.lower():
                return False, f"职位标题在黑名单中: {title}"
        return True, "符合条件"

    def filter_jobs(self, jobs: List[Dict]) -> List[Dict]:
        filtered = []
        for job in jobs:
            is_valid, reason = self.is_valid_job(job)
            if is_valid:
                job['score'] = self.calculate_score(job)
                filtered.append(job)
            else:
                logger.debug(f"职位被过滤: {job.get('title')} - {reason}")
        filtered.sort(key=lambda x: x.get('score', 0), reverse=True)
        logger.info(f"筛选完成: {len(jobs)} -> {len(filtered)} 个职位")
        return filtered

    def rank_jobs(self, jobs: List[Dict]) -> List[Dict]:
        for job in jobs:
            if 'score' not in job:
                job['score'] = self.calculate_score(job)
        return sorted(jobs, key=lambda x: x.get('score', 0), reverse=True)
