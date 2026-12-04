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

        # Go to Goods tab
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
        await page.screenshot(path="nom_create_opened.png")

        # Inspect opened window/form
        form_elements = await page.evaluate('''() => {
            const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
            const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
            if (!w) return null;
            return Array.from(w.querySelectorAll('input, select, textarea, button, .pressBoxTitle, .pressBox')).map(e => ({
                id: e.id,
                tag: e.tagName,
                text: e.innerText ? e.innerText.trim() : '',
                val: e.value,
                b: e.getBoundingClientRect()
            })).filter(e => e.b.width > 0 && e.b.height > 0);
        }''')
        print("NOM CREATE FORM ELEMENTS:", json.dumps(form_elements, ensure_ascii=False, indent=2), flush=True)

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
