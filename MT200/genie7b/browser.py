from playwright.sync_api import sync_playwright
with sync_playwright() as pw:
    browser=pw.chromium.launch(channel='chrome',headless=True)
    page=browser.new_page(viewport={'width':1360,'height':940})
    page.on("pageerror",lambda error:print(error))
    page.goto("http://127.0.0.1:18098/",wait_until='domcontentloaded')
    page.get_by_text("测短答",exact=True).click(timeout=10000)
    page.wait_for_function('document.querySelector("#speedmetrics").textContent.includes("收全")',timeout=10000)
    print(page.locator('#speedtest').inner_text())
    page.get_by_text('测原始回答',exact=True).click(timeout=5000)
    page.wait_for_function('document.querySelector("#speedmetrics").textContent.includes("收全")',timeout=10000)
    print(page.locator('#speedtest').inner_text())
    browser.close()
