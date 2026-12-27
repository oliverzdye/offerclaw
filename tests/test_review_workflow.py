"""Exercise the workbench search and approval paths with offline BS cards."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import api, auth
from src.boss_search import BossSearch
from src.boss_local_state import matches_job_url
from src.database import Database


def card(key, title, city="北京·海淀区", salary="\ue034\ue031-\ue037\ue031K·\ue032\ue037薪"):
    return f"""
    <li class="job-card-box">
      <div class="job-info">
        <div class="job-title">
          <a class="job-name" href="/job_detail/{key}.html">{title}</a>
          <span class="job-salary">{salary}</span>
        </div>
        <ul class="tag-list"><li>5-10年</li><li>本科</li></ul>
      </div>
      <div class="job-card-footer">
        <a class="boss-info"><span class="boss-name">公司{key}</span></a>
        <span class="company-location"> {city} </span>
      </div>
    </li>"""


class ReviewWorkflow(unittest.IsolatedAsyncioTestCase):
    def test_job_identity_is_the_complete_path_component(self):
        url = "https://www.zhipin.com/job_detail/new-id~.html?ref=search"
        self.assertTrue(matches_job_url(url, "new-id~"))
        self.assertFalse(matches_job_url(url, "new-id"))
        self.assertFalse(matches_job_url(url.replace("zhipin.com", "example.org"), "new-id~"))
        for extract in (api.extract_job_id_from_url, Database._extract_job_id_from_url):
            self.assertEqual(extract(url), "new-id~")
            self.assertEqual(extract("https://www.zhipin.com/?ref=/job_detail/x.html"), "")

    def reload_workspace(self):
        space = api.Workspace("review-test")
        self.addCleanup(api._current.reset, api._current.set(space))
        api.init_db()
        return space

    async def test_only_selected_matches_are_submitted_after_review(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(auth, "ROOT", root / "data"))
        self.enterContext(patch.object(api, "BASE_DIR", root))
        self.enterContext(patch.object(api, "external_slot", False))
        space = self.reload_workspace()
        cfg = api.load_config()
        cfg["apply"].update(greeting="已核对的固定招呼语", dry_run=True, min_score=40)
        cfg["apply"]["ai"]["enabled"] = False
        cfg["filter"]["keywords"]["exclude"] = ["外包"]
        cfg["filter"]["salary_range"]["min"] = 50
        api.save_config(cfg)
        api.save_apply_records([dict(company="历史公司", job_title="历史岗位",
                                     job_url="https://www.liepin.com/job/123.shtml")], "old")
        self.assertEqual((await api.get_pending_review_jobs(scope="current"))["total"], 0)
        self.assertIsNone(api.build_runtime_stats()["latest_pending_review_count"])

        pages = {
            "AI产品": (card("A", "AI产品负责人") + card("B", "AI产品经理")
                     + card("low", "产品运营") + card("away", "AI产品经理", "上海")),
            "产品经理": (card("B", "AI产品经理") + card("C~", "资深产品经理")
                       + card("out", "产品经理（外包）") + card("junior", "初级产品经理", salary="10-20K")),
            "无结果": "",
        }

        def search(session, keyword, city, page):
            self.assertEqual((city, page), ("北京", 1))
            return session.worker._parse_job_list(pages[keyword]) if pages[keyword] else []

        self.enterContext(patch.object(api, "Browser"))
        self.enterContext(patch.object(api.JobApplier, "open_boss_session"))
        self.enterContext(patch.object(api.JobApplier, "boss_logged_in", return_value=True))
        self.enterContext(patch.object(BossSearch, "search", autospec=True, side_effect=search))
        self.enterContext(patch.object(api, "wait_for_next_platform_apply", return_value=True))
        submit = self.enterContext(patch.object(api.JobApplier, "apply_job", return_value="dry_run"))
        await api.start_task(api.TaskConfig(platform="boss", keywords="AI产品、产品经理", city="北京",
                                            max_pages=1, review_first=True, min_score=40, dry_run=True))
        await space.state["current_task"]
        submit.assert_not_called()
        current = await api.get_pending_review_jobs(scope="current")
        self.assertEqual(current["total"], 3)
        self.assertEqual(api.build_runtime_stats()["latest_pending_review_count"], 3)
        rows = {row["company"]: row for row in current["records"]}
        self.assertEqual(set(rows), {"公司A", "公司B", "公司C~"})
        self.assertEqual(rows["公司A"]["job_title"], "AI产品负责人")
        self.assertEqual(rows["公司A"]["salary"], "30-60K·16薪")
        self.assertEqual(rows["公司A"]["location"], "北京·海淀区")

        space = self.reload_workspace()
        self.assertEqual(space.state["task_phase"], "review_pending")
        self.assertEqual(space.state["current_platform"], "boss")
        self.assertEqual(await api.get_pending_review_jobs(scope="current"), current)
        self.assertEqual(api.build_runtime_stats()["latest_pending_review_count"], 3)
        cfg["apply"]["greeting"] = "仅用于下一轮的新招呼语"
        api.save_config(cfg)
        await api.decide_review_jobs(api.ReviewDecisionPayload(
            record_ids=[rows["公司A"]["id"], rows["公司C~"]["id"]], decision="approved", dry_run=True))
        await space.state["current_task"]
        self.assertCountEqual([(call.args[0]["job_id"], call.args[0]["_ai_message"])
                               for call in submit.call_args_list],
                              [("A", "已核对的固定招呼语"), ("C~", "已核对的固定招呼语")])
        self.assertEqual([call.args[0]["_reviewed_greeting"] for call in submit.call_args_list],
                         ["已核对的固定招呼语"] * 2)
        remaining = await api.get_pending_review_jobs()
        self.assertCountEqual([row["company"] for row in remaining["records"]], ["公司B", "历史公司"])
        self.assertEqual(api.build_runtime_stats()["latest_pending_review_count"], 1)

        await api.start_task(api.TaskConfig(platform="boss", keywords="无结果", max_pages=1,
                                            review_first=True, min_score=40, dry_run=True))
        await space.state["current_task"]
        self.assertEqual(space.state["task_phase"], "review_pending")
        self.reload_workspace()
        self.assertEqual(api.build_runtime_stats()["latest_pending_review_count"], 0)
        self.assertEqual((await api.get_pending_review_jobs(scope="current"))["records"], [])
        self.assertEqual(await api.get_pending_review_jobs(), remaining)
        self.assertEqual(submit.call_count, 2)
