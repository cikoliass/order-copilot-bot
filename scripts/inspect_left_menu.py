import asyncio
import json
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def inspect():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={'width': 1920, 'height': 1080})
        web_url, user, password = get_1c_web_credentials()
        await page.goto(web_url, timeout=60000)
        await page.locator('input[name="openid.auth.user"]').fill(user)
        await page.locator('input[name="openid.auth.pwd"]').fill(password)
        await page.locator('input[type="submit"]').click()
        for _ in range(25):
            await page.wait_for_timeout(1000)
            c = await page.content()
            if 'Бот заказов' in c or 'Начальная страница' in c: break
        await page.wait_for_timeout(3000)
        await page.evaluate("() => { document.getElementById('preloader')?.remove(); }")

        # dump left menu
        items = await page.evaluate('''() => {
            return Array.from(document.querySelectorAll('*')).filter(e => {
                const b = e.getBoundingClientRect();
                return b.x < 150 && b.width > 30 && b.height > 15 && e.children.length === 0 && e.innerText?.trim();
            }).map(e => ({
                text: e.innerText.trim(),
                id: e.id,
                rect: e.getBoundingClientRect()
            }));
        }''')
        print("LEFT MENU:", json.dumps(items, ensure_ascii=False, indent=2))
        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
