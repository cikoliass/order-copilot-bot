import asyncio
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

        themes = await page.evaluate('''() => {
            return Array.from(document.querySelectorAll('[id*="theme"]')).map(e => ({
                id: e.id,
                text: e.innerText ? e.innerText.trim() : '',
                tag: e.tagName,
                b: e.getBoundingClientRect()
            }));
        }''')
        for t in themes:
            print(t, flush=True)
        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
