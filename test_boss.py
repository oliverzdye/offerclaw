from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(headless=False)
    page = browser.new_page()
    print("打开BOSS直聘...")
    page.goto("https://www.zhipin.com", timeout=30000)
    print("URL:", page.url)
    print("标题:", page.title())
    input("按Enter关闭...")
    browser.close()
