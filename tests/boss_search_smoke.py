"""Offline Chrome search. Run with SE_OFFLINE=true PYTHONPATH=. python tests/boss_search_smoke.py."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.boss_local_state import BossSecurityStop, LOGIN, VERIFY
from src.boss_search import SearchPageUnavailable
from src.browser import Browser
from src.database import Database
from src.job_applier import JobApplier


HTML = """<!doctype html><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'">
<span class="nav-figure">个人中心</span>
<div class="job-search-form"><div class="search-input-box">
  <input class="input" placeholder="搜索职位、公司" value="上次的关键词">
  <a class="search-map-btn">地图搜索</a>
  <a class="search-btn" ka="job_search_btn_click">搜索</a>
</div></div>
<div class="filter-condition">
  <div class="city-label" ka="switch_city_dialog_open"><span class="cur-city-label">上海</span></div>
</div>
<div class="city-select-dialog" hidden>
  <ul class="city-list"><li>北京周边</li><li>北京</li></ul>
</div>
<div class="job-recommend-result"></div>
<button class="pagination-next">下一页</button>
<script>
const find = s => document.querySelector(s);
const city = find('.cur-city-label'), dialog = find('.city-select-dialog');
const results = find('.job-recommend-result'), next = find('.pagination-next');
window.steps = [];
function card(id, i) {
  if (id === 'B' && 'MODE' === 'mixed') {
    return `<li class="job-card-box">
      <div class="job-info">
        <div class="job-title"><a class="job-name" href="/job_detail/B.html">产品经理B</a>
          <span class="job-salary">&#xe036;&#xe031;-&#xe039;&#xe031;K</span></div>
        <ul class="tag-list"><li>3-5年</li><li>本科</li></ul>
      </div>
      <div class="job-card-footer"><a class="boss-info"><span class="boss-name">新公司</span></a>
        <span class="company-location">北京·朝阳区</span></div>
    </li>`;
  }
  return `<div class="sub-li">
    <a class="job-info" ka="search_list_job_${i}" href="/job_detail/${id}.html?ref=${i}">
      <span class="job-name">产品经理${id}</span><span class="salary">25-35K</span>
    </a><span class="company-name">示例公司</span><span class="job-area">${'MODE' === 'missing' ? '' : '北京'}</span>
  </div>`;
}
results.innerHTML = card("old", 0);
find('.city-label').onclick = () => { steps.push("open-city"); dialog.hidden = false };
dialog.onclick = e => {
  if (!e.target.matches('li')) return;
  city.textContent = e.target.textContent;
  steps.push(city.textContent);
  dialog.hidden = true;
};
find('.search-map-btn').onclick = () => steps.push("map");
function show(page) {
  if ('MODE' === 'verify') {
    results.insertAdjacentHTML('beforebegin', '<div role="alert">请完成' + '验证</div>');
    for (const type of ['click', 'keydown', 'input']) {
      document.addEventListener(type, () => steps.push('after-challenge:' + type), true);
    }
    return;
  }
  results.innerHTML = '<ul class="job-rec-loading-list">加载中</ul>';
  setTimeout(() => {
    if ('MODE' === 'empty') results.innerHTML = '<div class="job-empty">暂无职位</div>';
    else results.innerHTML = (page === 1 ? ['A','A','B'] : ['C','C']).map(card).join('');
    next.disabled = page === 2 || 'MODE' === 'empty';
  }, 250);
}
find('.search-btn').onclick = () => {
  steps.push(['search', city.textContent, find('input').value]);
  show(1);
};
next.onclick = () => { steps.push('next'); show(2) };
if ('MODE' === 'scroll') {
  next.hidden = true;
  window.addEventListener('wheel', () => {
    steps.push('scroll');
    results.insertAdjacentHTML('beforeend', card('D', 4) + '<p class="no-more">没有更多职位</p>');
  }, {once: true});
}
</script>"""


class BossSearchSmoke(unittest.TestCase):
    def open_fixture(self, mode):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        page = root / "web/geek/jobs/index.html"
        page.parent.mkdir(parents=True)
        page.write_text(HTML.replace("MODE", mode), encoding="utf-8")
        config = {
            "search": {"platform": "boss", "keywords": "AI产品", "city_name": "北京",
                       "boss_ui_search": True, "strict_browser_search": True},
            "browser": {"headless": True, "keep_task_tab": True, "implicit_wait_seconds": 0},
            "apply": {"dry_run": True},
            "_storage_dir": str(root),
        }
        browser = Browser(config)
        self.addCleanup(browser.close)
        browser.init_driver()
        self.driver = browser.driver
        self.url = page.as_uri()
        self.driver.get(self.url)
        self.handle = self.driver.current_window_handle
        self.enterContext(patch.object(Browser, "is_boss_url", side_effect=lambda url: url == self.url))
        self.navigate = self.enterContext(patch.object(
            self.driver, "get", side_effect=AssertionError("Search must use the local form")))
        self.worker = JobApplier(config, browser, Database(str(root / "jobs.db")))
        self.fetch = self.enterContext(patch.object(
            self.worker, "_fetch_page_source_via_http", side_effect=AssertionError("No HTTP fallback")))

    def assert_actions(self, *extra):
        self.navigate.assert_not_called()
        self.fetch.assert_not_called()
        self.assertEqual(self.driver.window_handles, [self.handle])
        self.assertEqual(self.driver.current_url, self.url)
        self.assertEqual(self.driver.execute_script("return window.steps"),
                         ["open-city", "北京", ["search", "北京", "AI产品"], *extra])

    def test_search_and_next_page_use_the_original_tab_and_fresh_cards(self):
        self.open_fixture("jobs")
        first = self.worker.search_jobs(1)
        self.assertEqual([j["job_id"] for j in first], ["A", "B"])
        self.assertEqual((first[0]["title"], first[0]["company"], first[0]["salary"]),
                         ("产品经理A", "示例公司", "25-35K"))
        self.assert_actions()
        second = self.worker.search_jobs(2)
        self.assertEqual([j["job_id"] for j in second], ["C"])
        self.assert_actions("next")

    def test_empty_state_replaces_the_previous_results(self):
        self.open_fixture("empty")
        self.assertEqual(self.worker.search_jobs(1), [])
        self.assertTrue(self.driver.find_element("css selector", ".job-empty").is_displayed())
        self.assert_actions()

    def test_new_and_old_cards_can_share_one_list(self):
        self.open_fixture("mixed")
        jobs = self.worker.search_jobs(1)
        self.assertEqual([j["job_id"] for j in jobs], ["A", "B"])
        self.assertEqual([jobs[1][k] for k in ("title", "company", "location", "salary",
                                               "salary_min", "salary_max", "experience", "education")],
                         ["产品经理B", "新公司", "北京·朝阳区", "50-80K", 50, 80, "3-5年", "本科"])
        self.assert_actions()

    def test_unreadable_locations_do_not_become_an_empty_success(self):
        self.open_fixture("missing")
        with self.assertRaisesRegex(SearchPageUnavailable, "工作地点"):
            self.worker.search_jobs(1)
        self.assert_actions()

    def test_explicit_page_two_restore_only_returns_page_two(self):
        self.open_fixture("jobs")
        self.assertEqual([job["job_id"] for job in self.worker.search_jobs(2)], ["C"])
        self.assertEqual(self.worker.search_jobs(3), [])
        self.assertTrue(self.worker.boss_list_ended)
        self.assert_actions("next")

    def test_continuous_list_returns_only_new_cards_when_scrolled(self):
        self.open_fixture("scroll")
        self.assertEqual([j["job_id"] for j in self.worker.search_jobs(1)], ["A", "B"])
        self.assertEqual([j["job_id"] for j in self.worker.search_jobs(2)], ["D"])
        self.assertTrue(self.worker.boss_list_ended)
        self.assertEqual(self.worker.search_jobs(3), [])
        self.assert_actions("scroll")

    def test_sign_in_form_or_verification_frame_stops_before_any_click(self):
        self.open_fixture("jobs")
        for content, expected in [('<div class="login-dialog">登录</div>', LOGIN),
                                  ('<iframe title="安全验证"></iframe>', VERIFY)]:
            with self.subTest(expected=expected):
                self.driver.execute_script("document.body.insertAdjacentHTML('afterbegin', arguments[0])", content)
                with self.assertRaises(BossSecurityStop) as result:
                    self.worker.search_jobs(1)
                self.assertEqual(str(result.exception), expected)
                self.assertEqual(self.driver.execute_script("return window.steps"), [])
                self.navigate.assert_not_called()
                self.driver.execute_script("document.body.firstElementChild.remove()")

    def test_challenge_stops_search_even_if_old_cards_and_next_are_visible(self):
        self.open_fixture("verify")
        with self.assertRaises(BossSecurityStop) as raised:
            self.worker.search_jobs(1)
        self.assertEqual(str(raised.exception), VERIFY)
        self.assert_actions()


if __name__ == "__main__":
    unittest.main()
