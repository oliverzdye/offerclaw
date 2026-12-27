"""Search the visible BOSS job list in the signed-in workbench tab."""
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlsplit

from selenium.common.exceptions import StaleElementReferenceException, TimeoutException, WebDriverException
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.actions.wheel_input import ScrollOrigin
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait

from . import boss_local_state as boss
from .browser import Browser


class SearchHint(Enum):
    CURRENT_TAB = "请在当前 BS 标签页打开职位搜索页后恢复任务。"
    CITY_OPTION = "未找到城市选项，请在 BS 核对搜索城市后恢复任务。"
    CITY_CHOICE = "请选择方案中的城市，再恢复任务。"
    CITY_CHANGED = "搜索城市尚未更新，请核对城市后恢复任务。"
    LIST_UPDATE = "未确认职位列表已更新，请检查 BS 搜索条件和当前页面后恢复任务。"
    SEARCH_PAGE = "请在 BS 的原标签页打开职位搜索页后恢复任务。"
    REOPEN = "请重新打开 BS 职位搜索页后恢复任务。"
    KEYWORD = "请检查 BS 搜索关键词后恢复任务。"
    CONDITIONS = "BS 搜索条件或职位列表已变化，请核对后恢复任务。"
    PAGE = "请核对搜索关键词、城市和页码。"
    NO_NEW_JOBS = "未找到可确认的新职位，请核对 BS 列表后恢复任务。"
    LOCATION = "未能读取本页职位的工作地点，请在 BS 核对职位列表后恢复任务。"
    CONTROLS = "请检查原标签页的 BS 搜索控件后恢复任务。"


class SearchPageUnavailable(RuntimeError):
    """Expose only predefined search guidance, never a browser exception."""

    def __init__(self, hint: SearchHint):
        self.public_hint = hint.value if isinstance(hint, SearchHint) else SearchHint.CONTROLS.value
        super().__init__(self.public_hint)


_QUERY = ('.job-search-form .search-input-box input.input, .job-search-form input[name="query"], '
          '.search-box input.ipt-search, .search-form input[name="query"], '
          '.search-box input[placeholder*="搜索职位"]')
_BUTTON = ('.job-search-form .search-btn, .search-form .btn-search, .search-box .btn-search, '
           '.search-box .search-btn, .search-form button[type="submit"]')
_CITY = '.filter-condition .city-label, .city-label[ka="switch_city_dialog_open"], .search-box .city-select'
_HOME_CITY = '.nav-city-selected, .nav-city .city-name, .city-choose .city-text'
_CHOICES = ('.city-select-dialog .city-list li, .city-select-dialog [role="option"], '
            '.city-select-dialog a, .city-select-dialog .city-item, '
            '.city-box .city-list li, .city-box .city-list a, .city-dialog .city-list li')
_NEXT = '.pagination-next, .pagination .next, .pagination [aria-label="下一页"], .pagination .ui-icon-arrow-right'
_CARDS = ('a.job-info[href*="/job_detail/"], .job-card-wrapper a[href*="/job_detail/"], '
          '.job-card-box a[href*="/job_detail/"], .search-job-list .job-card a[href*="/job_detail/"]')

# Read only rendered list items. Older cards sometimes remain hidden in the
# same document while the next page loads. Never parse a whole page as a batch.
_READ_LIST = """
const visible = el => el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
const any = selector => Array.from(document.querySelectorAll(selector)).some(visible);
const links = Array.from(document.querySelectorAll(arguments[0])).filter(visible);
const rows = links.map(el => (el.closest('.sub-li,.job-card-box,.job-card-wrapper,.job-card') || el).outerHTML);
const empty = Array.from(document.querySelectorAll('.job-empty, .job-list-empty')).find(visible);
return {
    loading: document.readyState === 'loading' || any('.job-rec-loading-list,.job-list-loading,.job-list[aria-busy="true"]'),
    end: any('.job-list .no-more,.job-list-box .no-more,.job-recommend-result .no-more,.job-list-end'),
    empty: !!empty, first: links[0] || empty || null, last: links[links.length-1] || null,
    ids: links.map(el => el.getAttribute('href').split(/[?#]/)[0]), html: rows.join('')};
"""


@dataclass
class _Page:
    ids: frozenset
    first: object
    last: object
    html: str
    end: bool


class BossSearch:
    def __init__(self, applier):
        self.worker = applier
        self.browser = applier.browser
        self.driver = self.browser.driver
        self.query = None
        self.number = 0
        self.current = None
        self.exhausted = False

    def _guard(self):
        self.worker._raise_if_interrupted("检查职位搜索页")
        current = self.worker.ensure_boss_access()
        if not Browser.is_boss_url(current):
            raise boss.BossSecurityStop(boss.LOGIN)

    def _wait(self, read, hint, seconds=12):
        def observe(_):
            self._guard()
            return read()
        try:
            return WebDriverWait(self.driver, seconds, poll_frequency=.25,
                                 ignored_exceptions=(StaleElementReferenceException,)).until(observe)
        except TimeoutException as exc:
            self._guard()
            raise SearchPageUnavailable(hint) from exc

    def _visible(self, selector, label=None):
        for element in self.driver.find_elements(By.CSS_SELECTOR, selector):
            if element.is_displayed() and (label is None or element.text.strip() == label):
                return element
        return None

    def _click(self, element):
        self._guard()
        if (not element.is_enabled() or element.get_attribute("aria-disabled") == "true"
                or element.get_dom_attribute("target") == "_blank"):
            raise SearchPageUnavailable(SearchHint.CURRENT_TAB)
        element.click()
        self._guard()

    def _city(self):
        label = self._visible('.filter-condition .cur-city-label, .city-label .cur-city-label')
        label = label or self._visible(_CITY) or self._visible(_HOME_CITY)
        return label.text.strip().removesuffix("市") if label else ""

    def _choose_city(self, city):
        if self._city() == city:
            return
        trigger = self._wait(lambda: self._visible(_CITY) or self._visible('.nav-city .switch-city, .nav-city-box .switch-city')
                             or self._visible(_HOME_CITY), SearchHint.CITY_OPTION)
        self._click(trigger)
        choice = self._wait(lambda: self._visible(_CHOICES, city) or self._visible(_CHOICES, city + "市"),
                            SearchHint.CITY_CHOICE)
        self._click(choice)
        self._wait(lambda: self._city() == city, SearchHint.CITY_CHANGED)

    def _snapshot(self):
        data = self.browser.execute_script(_READ_LIST, _CARDS)
        if data["loading"] or (not data["ids"] and not data["empty"]):
            return None
        return _Page(frozenset(urlsplit(href).path for href in data["ids"]), data["first"], data["last"], data["html"],
                     data["end"] or not data["ids"])

    def _changed(self, before, *, next_page=False):
        def fresh():
            result = self._snapshot()
            if not result:
                return False
            field = self._visible(_QUERY)
            if not field or field.get_property("value").strip() != self.query[0] or self._city() != self.query[1]:
                return False
            if before and before.ids == result.ids:
                if next_page and result.end:
                    return _Page(frozenset(), None, None, "", True)
                if next_page or before.first == result.first:
                    return False
            return result
        return self._wait(fresh, SearchHint.LIST_UPDATE, 25)

    def _submit(self):
        keyword, city = self.query
        if not self._visible(_QUERY):
            # Signed-in landing pages may only show a navigation link.
            nav = self._visible('.nav a[href*="/web/geek/job"], .nav a[href*="/job_detail/"]', "职位")
            if nav and Browser.is_boss_url(nav.get_attribute("href") or ""):
                self._click(nav)
        self._wait(lambda: self._visible(_QUERY), SearchHint.SEARCH_PAGE)
        self._choose_city(city)
        # City changes can replace the entire form.
        field = self._wait(lambda: self._visible(_QUERY), SearchHint.REOPEN)
        self._click(field)
        field.clear()
        self._guard()
        field.send_keys(keyword)
        self._wait(lambda: field.get_property("value").strip() == keyword, SearchHint.KEYWORD)
        button = self._wait(lambda: self._visible(_BUTTON), SearchHint.SEARCH_PAGE)
        before = self._snapshot()
        self._click(button)
        return self._changed(before)

    def _advance(self):
        old = self.current
        self._guard()
        current = self._snapshot()
        field = self._visible(_QUERY)
        if (not current or old.ids != current.ids or not field or
                (field.get_property("value").strip(), self._city()) != self.query):
            raise SearchPageUnavailable(SearchHint.CONDITIONS)
        button = self._visible(_NEXT)
        if button:
            if (not button.is_enabled() or button.get_attribute("aria-disabled") == "true"
                    or "disabled" in (button.get_attribute("class") or "").split()):
                self.exhausted = True
                return None
            self._click(button)
        elif current.last:
            # The continuous list has no page buttons. Scroll only the job list.
            self._guard()
            ActionChains(self.driver).scroll_to_element(current.last).perform()
            self._guard()
            updated = self._snapshot()
            if updated and updated.ids == current.ids and not updated.end:
                self._guard()
                ActionChains(self.driver).scroll_from_origin(ScrollOrigin.from_element(current.last), 0, 480).perform()
        return self._changed(old, next_page=True)

    def search(self, keyword, city, page):
        self._guard()
        query = (keyword.strip(), city.strip().removesuffix("市"))
        if page < 1 or not all(query):
            raise SearchPageUnavailable(SearchHint.PAGE)
        try:
            # After an explicit checkpoint restore, traverse the visible list
            # to the saved page without staging earlier pages a second time.
            if self.query != query or page <= self.number or not self.current:
                self.query = query
                self.current = self._submit()
                self.number = 1
                self.exhausted = self.current.end
            previous = set()
            while self.number < page:
                if self.exhausted:
                    return []
                previous = self.current.ids
                result = self._advance()
                if self.exhausted:
                    return []
                self.current = result
                self.number += 1
                self.exhausted = result.end
            self._guard()
            if not self.current.ids:
                return []
            jobs = self.worker._parse_job_list(self.current.html)
            jobs = [job for job in jobs if boss.matches_job_url(job["url"], job["job_id"])
                    and urlsplit(job["url"]).path not in previous]
            if not jobs:
                raise SearchPageUnavailable(SearchHint.NO_NEW_JOBS)
            if not any(job.get("location") for job in jobs):
                raise SearchPageUnavailable(SearchHint.LOCATION)
            return jobs
        except WebDriverException as exc:
            # A redirect or a verification overlay can interrupt an in-flight click.
            self._guard()
            raise SearchPageUnavailable(SearchHint.CONTROLS) from exc
