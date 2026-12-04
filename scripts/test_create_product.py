import asyncio
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def test_create_product():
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

        # Open order creation
        cmd = page.locator('#cmd_2_2')
        if not await cmd.is_visible():
            sales_btn = page.locator('#themesCell_theme_3, span:has-text("Продажи")').first
            if await sales_btn.count() > 0:
                await sales_btn.click()
            else:
                await page.mouse.click(108, 189)
            await page.wait_for_timeout(1500)

        if await cmd.is_visible():
            await cmd.click()
        else:
            await page.mouse.click(1344, 194)

        await page.locator('[id^="thpage_"][id$="_ГруппаТовары"]').wait_for(timeout=35000)
        await page.wait_for_timeout(2000)

        # Switch to Товары
        await page.locator('[id^="thpage_"][id$="_ГруппаТовары"]').click()
        await page.wait_for_timeout(1500)

        # Click Add
        add_btn = await page.evaluate("""() => {
            const all = Array.from(document.querySelectorAll('*'));
            const b = all.find(e => e.innerText && e.innerText.trim() === 'Добавить' && e.getBoundingClientRect().top > 200 && e.getBoundingClientRect().top < 300);
            return b ? { x: b.getBoundingClientRect().x + b.getBoundingClientRect().width / 2, y: b.getBoundingClientRect().y + b.getBoundingClientRect().height / 2 } : { x: 282, y: 260 };
        }""")
        await page.mouse.click(add_btn["x"], add_btn["y"])
        await page.wait_for_timeout(1500)

        # Press F4 to open modal
        await page.keyboard.press("F4")
        await page.wait_for_timeout(2500)

        # Click "Создать" at (725, 227)
        print("Clicking Создать at 725, 227...", flush=True)
        await page.mouse.click(725, 227)
        await page.wait_for_timeout(3000)

        # Fill "Рабочее наименование"
        # In nom_create_opened.png, the input for "Рабочее наименование" has a red dotted underline
        # Let's find inputs in the active tab (Номенклатура (создание))
        inputs = await page.evaluate('''() => {
            return Array.from(document.querySelectorAll('input')).map(e => ({
                id: e.id,
                b: e.getBoundingClientRect()
            })).filter(e => e.b.width > 100 && e.b.top > 200 && e.b.left > 200);
        }''')
        print("Inputs in create form:", inputs, flush=True)

        # The input for name is at ~ (310, 280)
        await page.mouse.click(310, 280)
        await page.wait_for_timeout(300)
        await page.keyboard.type("Картофель свежий мытый калиброванный 1кг", delay=40)
        await page.wait_for_timeout(500)

        # The input for unit is at ~ (460, 635)
        # Let's find unit input
        unit_input = await page.evaluate('''() => {
            const all = Array.from(document.querySelectorAll('input'));
            const el = all.find(e => {
                const b = e.getBoundingClientRect();
                return b.left > 400 && b.left < 550 && b.top > 600 && b.top < 680;
            });
            if (el) {
                const b = el.getBoundingClientRect();
                return { x: b.x + b.width/2, y: b.y + b.height/2, id: el.id };
            }
            return null;
        }''')
        print("Unit input:", unit_input, flush=True)
        if unit_input:
            await page.mouse.click(unit_input['x'], unit_input['y'])
            await page.wait_for_timeout(300)
            await page.keyboard.type("кг", delay=50)
            await page.keyboard.press("Enter")
            await page.wait_for_timeout(500)

        await page.screenshot(path="nom_create_filled.png")
        print("Saved nom_create_filled.png", flush=True)

        # Click "Записать и закрыть" at (160, 147)
        print("Clicking Записать и закрыть at 160, 147...", flush=True)
        await page.mouse.click(160, 147)
        await page.wait_for_timeout(4000)

        await page.screenshot(path="after_nom_saved.png")
        print("Saved after_nom_saved.png", flush=True)

        await browser.close()

if __name__ == '__main__':
    asyncio.run(test_create_product())
