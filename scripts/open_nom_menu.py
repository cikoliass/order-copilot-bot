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

        # Click НСИ и администрирование at (100, 385)
        await page.mouse.click(100, 385)
        await page.wait_for_timeout(2000)
        await page.screenshot(path="menu_nsi.png")

        # Click on Номенклатура
        nom = await page.evaluate('''() => {
            const all = Array.from(document.querySelectorAll('*'));
            const el = all.find(e => e.innerText && e.innerText.trim() === 'Номенклатура' && e.getBoundingClientRect().x > 150);
            if (el) {
                const b = el.getBoundingClientRect();
                return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
            }
            return null;
        }''')
        print("Nom coords:", nom, flush=True)
        if nom:
            await page.mouse.click(nom["x"], nom["y"])
            await page.wait_for_timeout(4000)
            await page.screenshot(path="nom_page.png")

            # Click "Еще" on toolbar
            more_btn = await page.evaluate('''() => {
                const all = Array.from(document.querySelectorAll('*'));
                const el = all.find(e => e.innerText && e.innerText.trim() === 'Еще' && e.getBoundingClientRect().y < 200 && e.getBoundingClientRect().x > 1500);
                if (el) {
                    const b = el.getBoundingClientRect();
                    return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
                }
                return null;
            }''')
            print("More btn coords:", more_btn, flush=True)
            if more_btn:
                await page.mouse.click(more_btn["x"], more_btn["y"])
                await page.wait_for_timeout(1500)
                await page.screenshot(path="nom_more_menu.png")

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
