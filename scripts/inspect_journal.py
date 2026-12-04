import asyncio
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def inspect_journal():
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

        # Open sales
        await page.locator('#themesCell_theme_3, span:has-text("Продажи")').first.click()
        await page.wait_for_timeout(1500)

        # Click on 'Заказы клиентов' (list)
        list_link = await page.evaluate('''() => {
            const all = Array.from(document.querySelectorAll('*'));
            const f = all.find(e => e.innerText && e.innerText.trim() === 'Заказы клиентов' && e.getBoundingClientRect().width > 0);
            if (f) {
                const b = f.getBoundingClientRect();
                return { x: b.x + b.width/2, y: b.y + b.height/2, text: f.innerText };
            }
            return null;
        }''')
        print('Orders list link:', list_link)
        if list_link:
            await page.mouse.click(list_link['x'], list_link['y'])
            await page.wait_for_timeout(4000)
            await page.screenshot(path='orders_journal_after_test.png')
            print('Saved orders_journal_after_test.png')

            # Let's extract rows from the journal table
            rows = await page.evaluate('''() => {
                const textNodes = Array.from(document.querySelectorAll('.gridBoxText'));
                return textNodes.map(t => t.innerText.trim()).filter(t => t.length > 0).slice(0, 50);
            }''')
            print('Journal rows:', rows[:30])

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect_journal())
