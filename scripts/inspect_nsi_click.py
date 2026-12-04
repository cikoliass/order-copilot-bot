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

        # Click exactly on center of themesCell_theme_8 (108, 393)
        print("Clicking NSI at 108, 393...", flush=True)
        await page.mouse.click(108, 393)
        await page.wait_for_timeout(2500)
        await page.screenshot(path="nsi_clicked.png")

        # Find all visible links/buttons
        items = await page.evaluate('''() => {
            return Array.from(document.querySelectorAll('*')).filter(e => {
                const b = e.getBoundingClientRect();
                return b.x > 210 && b.x < 1500 && b.y > 50 && b.y < 900 && b.width > 20 && b.height > 10 && e.children.length === 0 && e.innerText?.trim();
            }).map(e => ({
                text: e.innerText.trim(),
                x: e.getBoundingClientRect().x + e.getBoundingClientRect().width/2,
                y: e.getBoundingClientRect().y + e.getBoundingClientRect().height/2
            }));
        }''')
        print(f"Total items visible: {len(items)}", flush=True)
        for it in items:
            t = it['text']
            if any(k in t.lower() for k in ['номенклатур', 'загруз', 'файл', 'начальн', 'импорт', 'классификатор', 'ввод']):
                print("->", it, flush=True)

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
