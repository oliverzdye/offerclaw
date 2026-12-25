import json
import os
from typing import Any, Dict, List, Optional

from loguru import logger

try:
    from openai import OpenAI
except ImportError:  # pragma: no cover
    OpenAI = None


class ApplyAIAssistant:
    """Generate job-specific greeting messages using profile + LLM."""

    def __init__(self, config: Dict[str, Any]):
        apply_config = config.get("apply", {})
        self.ai_config = apply_config.get("ai", {})
        self.default_greeting = apply_config.get(
            "greeting",
            "您好，我对这个岗位很感兴趣，期待进一步沟通。",
        )

        self.enabled = bool(self.ai_config.get("enabled", False))
        self.max_message_length = int(self.ai_config.get("max_message_length", 180))
        self.temperature = float(self.ai_config.get("temperature", 0.2))
        self.model = self.ai_config.get("model", "gpt-4o-mini")
        self.base_url = self.ai_config.get("base_url") or os.getenv("OPENAI_BASE_URL")
        self.api_key = self.ai_config.get("api_key") or os.getenv("OPENAI_API_KEY")
        self.profile = self._load_profile(self.ai_config.get("profile_path"))
        self.client = self._build_client()
        self._usage = {"model_calls": 0, "input_tokens": 0, "output_tokens": 0}

    def usage_totals(self) -> Dict[str, int]:
        return dict(self._usage)

    def _build_client(self):
        if not self.enabled:
            logger.info("AI消息生成功能未启用，使用模板问候语")
            return None

        if OpenAI is None:
            logger.warning("未安装 openai 包，回退到模板问候语")
            return None

        if not self.api_key:
            logger.warning("未配置 OPENAI_API_KEY，回退到模板问候语")
            return None

        try:
            if self.base_url:
                return OpenAI(api_key=self.api_key, base_url=self.base_url)
            return OpenAI(api_key=self.api_key)
        except Exception as exc:
            logger.warning(f"初始化AI客户端失败，回退到模板问候语: {exc}")
            return None

    def _load_profile(self, path: Optional[str]) -> Dict[str, Any]:
        if not path:
            return {}

        resolved_path = os.path.abspath(os.path.expanduser(path))
        if not os.path.exists(resolved_path):
            logger.warning(f"候选人画像文件不存在: {resolved_path}")
            return {}

        try:
            with open(resolved_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            logger.warning(f"读取候选人画像失败: {exc}")
            return {}

    def _get_nested(self, data: Dict[str, Any], path: str) -> Any:
        current: Any = data
        for key in path.split("."):
            if not isinstance(current, dict) or key not in current:
                return None
            current = current[key]
        return current

    def _get_first(self, *paths: str) -> Any:
        for path in paths:
            value = self._get_nested(self.profile, path)
            if value not in (None, "", [], {}):
                return value
        return None

    def _profile_summary(self) -> str:
        if not self.profile:
            return "未提供候选人画像。"

        name = self._get_first("full_name", "personal.full_name") or "候选人"
        title = self._get_first("target_title", "experience.current_title") or ""
        years = self._get_first("years_experience", "experience.years_total") or ""
        location = self._get_first("current_location", "personal.location") or ""

        skills: List[str] = []
        for key in ("core_skills", "skills.core", "skills.programming_languages", "skills.tools"):
            value = self._get_nested(self.profile, key)
            if isinstance(value, list):
                skills.extend([str(item).strip() for item in value if str(item).strip()])
        skills = list(dict.fromkeys(skills))[:10]

        highlights = self._get_first("highlights", "experience.specializations")
        if not isinstance(highlights, list):
            highlights = []

        lines = [f"姓名: {name}"]
        if title:
            lines.append(f"目标/当前岗位: {title}")
        if years:
            lines.append(f"工作年限: {years}")
        if location:
            lines.append(f"地点: {location}")
        if skills:
            lines.append(f"核心技能: {', '.join(skills)}")
        if highlights:
            lines.append(f"经历亮点: {', '.join([str(i) for i in highlights[:5]])}")

        return "\n".join(lines)

    def _fallback_message(self, job: Dict[str, Any]) -> str:
        company = job.get("company", "贵公司")
        title = job.get("title", "该岗位")

        skill_words = self._get_first("core_skills", "skills.core", "skills.programming_languages")
        if isinstance(skill_words, list) and skill_words:
            top_skills = "、".join([str(v) for v in skill_words[:3]])
            msg = (
                f"您好，我关注到{company}的{title}岗位，"
                f"我在{top_skills}方面有较强实战经验，期待进一步沟通，谢谢。"
            )
            return self._sanitize_message(msg)

        return self._sanitize_message(self.default_greeting)

    def _sanitize_message(self, text: str) -> str:
        text = (text or "").replace("\n", " ").replace("\r", " ")
        text = " ".join(text.split()).strip(" \t\"'“”")
        if not text:
            text = self.default_greeting
        if len(text) > self.max_message_length:
            text = text[: self.max_message_length].rstrip("，,。.") + "。"
        return text

    def generate_message(self, job: Dict[str, Any]) -> str:
        """Generate a personalized message for the target job."""
        if not self.client:
            return self._fallback_message(job)

        company = job.get("company", "")
        title = job.get("title", "")
        salary = job.get("salary", "")
        location = job.get("location", "")
        experience = job.get("experience", "")
        detail = (job.get("description") or "")[:1000]

        system_prompt = (
            "你是求职自动化助手。"
            "请基于候选人真实资料和职位描述，输出一段用于Boss直聘首次沟通的中文消息。"
            "必须简短、专业、真诚，不得编造经历，不要使用列表、标题或markdown。"
            f"最终文本不超过{self.max_message_length}个中文字符。"
        )
        user_prompt = (
            "[候选人资料]\n"
            f"{self._profile_summary()}\n\n"
            "[职位信息]\n"
            f"公司: {company}\n"
            f"岗位: {title}\n"
            f"薪资: {salary}\n"
            f"地点: {location}\n"
            f"经验要求: {experience}\n"
            f"职位描述: {detail}\n\n"
            "请直接给出最终沟通消息。"
        )

        try:
            self._usage["model_calls"] += 1
            response = self.client.chat.completions.create(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=self.temperature,
            )
            usage = getattr(response, "usage", None)
            self._usage["input_tokens"] += int(getattr(usage, "prompt_tokens", 0) or 0)
            self._usage["output_tokens"] += int(getattr(usage, "completion_tokens", 0) or 0)
            content = response.choices[0].message.content if response.choices else ""
            message = self._sanitize_message(content or "")
            if not message:
                return self._fallback_message(job)
            return message
        except Exception as exc:
            logger.warning(f"AI生成消息失败，回退模板: {exc}")
            return self._fallback_message(job)
