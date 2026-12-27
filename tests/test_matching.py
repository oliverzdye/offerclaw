import io
import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile
from unittest.mock import patch
from bs4 import BeautifulSoup
from src.job_filter import JobFilter
from src.job_applier import JobApplier
from src.resume_text import read_resume


def docx(text):
    buf = io.BytesIO()
    with ZipFile(buf, "w") as archive:
        archive.writestr("word/document.xml", f'<document><p><r><t>{text}</t></r></p></document>')
    return buf.getvalue()


class Matching(unittest.TestCase):
    def setUp(self):
        self.cfg = {"search":{"keywords":"AI产品、产品经理"}, "filter":{"salary_range":{"min":0,"max":0}}}
        self.job = {"title":"AI产品经理", "location":"北京", "salary":"25-30K"}

    def test_only_evidence_counts(self):
        rules = JobFilter(self.cfg)
        row = rules.filter_jobs([self.job])[0]
        result = row["match_result"]
        self.assertEqual(result["ceiling"], 75)
        self.assertFalse(result["has_resume"])
        self.assertEqual(len(result["parts"]), 1)
        self.assertEqual(row["score"], rules.calculate_score(dict(row, salary="80-120K")))
        self.assertGreater(row["score"], rules.calculate_score(dict(row, title="海外产品经理")))
        split = rules.calculate_score(dict(row, title="AI软件产品总监"))
        self.assertGreater(split, rules.calculate_score(dict(row, title="软件产品总监")))
        self.assertLess(split, rules.calculate_score(dict(row, title="AI产品总监")))
        self.assertEqual(rules.filter_jobs([dict(row, title="出纳")]), [])
        self.cfg["filter"]["salary_range"] = {"min":30, "max":50}
        rules = JobFilter(self.cfg)
        self.assertGreater(rules.calculate_score(dict(row,salary="32-45K")), rules.calculate_score(row))

    def test_resume_and_duties(self):
        self.cfg["apply"] = {"resume_file":"a.docx"}
        resume = "隐私姓名 6年工作经验，金融产品负责人。主导银行 AI Agent 项目，搭建知识库和RAG。"
        job = dict(self.job, title="金融 AI产品负责人", description="主导智能体项目，搭建知识库和RAG。", experience="5-8年")
        with patch("src.matching.read_resume", return_value=resume) as read:
            rules = JobFilter(self.cfg)
            good = rules.evaluate(job)
            other = rules.evaluate(dict(job, title="教育 AI产品实习生", description="机器学习，开发推荐系统", experience="8年以上"))
            partial = rules.evaluate(self.job)
            read.assert_called_once()
        self.assertGreater(good["score"], other["score"])
        self.assertEqual(good["ceiling"], 100)
        self.assertEqual(partial["ceiling"], 85)
        self.assertIn("教育", "".join(other["gaps"]))
        self.assertNotIn("隐私姓名", json.dumps(good, ensure_ascii=False))
        for result in (good, other, partial):
            self.assertAlmostEqual(sum(p["points"] for p in result["parts"]), result["score"])
            self.assertAlmostEqual(sum(p["limit"] for p in result["parts"]), result["ceiling"])
            self.assertTrue(all(0 <= p["points"] <= p["limit"] for p in result["parts"]))

    def test_review_uses_all_plan_keywords_and_inclusive_score_cutoff(self):
        self.cfg["search"].update(keywords="产品经理", match_keywords=["AI产品", "产品经理"])
        self.cfg["apply"] = {"require_confirmation": True, "min_score": 40}
        job = dict(self.job, title="AI产品负责人")
        matched = JobFilter(self.cfg).filter_jobs([job, dict(self.job, title="产品运营")])
        self.assertEqual(matched, [job])
        self.cfg["apply"]["min_score"] = job["score"]
        self.assertEqual(JobFilter(self.cfg).filter_jobs([job]), [job])
        self.cfg["apply"]["min_score"] += 0.1
        self.assertEqual(JobFilter(self.cfg).filter_jobs([job]), [])

    def test_extract_documents_and_missing_text(self):
        import pymupdf
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "a.docx"
            path.write_bytes(docx("AI 产品经理"))
            self.assertIn("产品经理", read_resume(str(path)))
            path = path.with_suffix(".pdf")
            with pymupdf.open() as pdf:
                pdf.new_page().insert_text((50, 70), "Python project")
                pdf.save(path)
            self.assertIn("Python project", read_resume(str(path)))
            path.write_bytes(b"invalid")
            self.assertEqual(read_resume(str(path)), "")

    def test_card_fields_are_retained(self):
        card = BeautifulSoup('<div class="job-desc">用户研究</div><div class="job-tags"><span>金融</span></div>', 'html.parser')
        fields = JobApplier._card_requirements(card)
        row = JobFilter(self.cfg).filter_jobs([{**self.job, **fields}])[0]
        self.assertEqual(row["match_input"]["description"], "用户研究")
        self.assertEqual(row["match_input"]["tags"], "金融")
