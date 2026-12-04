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
        for _ in range(30):
            await page.wait_for_timeout(1000)
            c = await page.content()
            if 'Бот заказов' in c or 'Начальная страница' in c or 'Продажи' in c: break
        await page.wait_for_timeout(3000)
        await page.evaluate("() => { document.getElementById('preloader')?.remove(); }")

        # Open НСИ и администрирование
        await page.mouse.click(100, 385)
        await page.wait_for_timeout(2000)

        # Click Номенклатура
        nom = await page.evaluate('''() => {
            const all = Array.from(document.querySelectorAll('*'));
            const el = all.find(e => e.innerText && e.innerText.trim() === 'Номенклатура' && e.getBoundingClientRect().x > 150);
            if (el) {
                const b = el.getBoundingClientRect();
                return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
            }
            return null;
        }''')
        if nom:
            await page.mouse.click(nom["x"], nom["y"])
            await page.wait_for_timeout(3000)

            # Click 'Еще' at (735, 155)
            print("Clicking Еще at (735, 155)...", flush=True)
            await page.mouse.click(735, 155)
            await page.wait_for_timeout(1500)
            await page.screenshot(path="nom_more_opened.png")
            print("Saved nom_more_opened.png", flush=True)

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
