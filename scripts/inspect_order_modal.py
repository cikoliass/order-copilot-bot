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

        # Inspect date / shipment fields on main tab
        inputs = await page.evaluate('''() => {
            return Array.from(document.querySelectorAll('input, select, textarea')).map(e => ({
                id: e.id,
                name: e.name,
                placeholder: e.placeholder,
                value: e.value,
                b: e.getBoundingClientRect()
            })).filter(e => e.b.width > 0 && e.b.height > 0);
        }''')
        print("INPUTS on main tab:", json.dumps(inputs, ensure_ascii=False, indent=2), flush=True)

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

        # Inspect elements inside modal
        modal_info = await page.evaluate('''() => {
            const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
            const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
            if (!w) return null;
            return Array.from(w.querySelectorAll('*')).filter(e => {
                const b = e.getBoundingClientRect();
                return b.width > 0 && b.height > 0 && e.children.length === 0 && e.innerText?.trim();
            }).map(e => ({
                text: e.innerText.trim(),
                tag: e.tagName,
                cls: e.className,
                b: e.getBoundingClientRect()
            }));
        }''')
        print("MODAL ELEMENTS:", json.dumps(modal_info, ensure_ascii=False, indent=2), flush=True)

        await page.screenshot(path="order_modal_inspect.png")
        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
