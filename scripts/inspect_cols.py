import asyncio
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def inspect_more():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={'width': 1920, 'height': 1080})
        web_url, user, password = get_1c_web_credentials()
        await page.goto(web_url, timeout=60000)
        await page.locator('input[name="openid.auth.user"]').fill(user)
        await page.locator('input[name="openid.auth.pwd"]').fill(password)
        await page.locator('input[type="submit"]').click()

        for _ in range(30):
            await page.wait_for_timeout(1000)
            res = await page.evaluate("() => !document.querySelector('.splash, #splash') && !!document.querySelector('#themesCell_theme_3, .themeCell')")
            if res:
                break
        await page.wait_for_timeout(2000)
        await page.locator('#themesCell_theme_3, span:has-text("Продажи")').first.click()
        await page.wait_for_timeout(1500)
        await page.locator('#cmd_2_2_txt').click()
        await page.wait_for_timeout(4000)
        await page.locator('[id^="thpage_"][id$="_ГруппаТовары"]').click()
        await page.wait_for_timeout(1500)

        cols = await page.evaluate('''() => {
            const boxes = Array.from(document.querySelectorAll('.gridHead .gridBox'));
            return boxes.map(b => {
                const r = b.getBoundingClientRect();
                return { text: b.innerText?.trim(), x: Math.round(r.x), w: Math.round(r.width), center: Math.round(r.x + r.width/2) };
            });
        }''')
        for c in cols:
            print(c)
        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect_more())
