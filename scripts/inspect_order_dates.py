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
        await page.wait_for_timeout(4000)
        await page.evaluate("() => { document.getElementById('preloader')?.remove(); }")

        # Open order creation
        cmd = page.locator('#cmd_2_2')
        if not await cmd.is_visible():
            sales_btn = page.locator('#themesCell_theme_3, span:has-text("Продажи")').first
            if await sales_btn.count() > 0:
                await sales_btn.click()
            else:
                await page.mouse.click(108, 189)
            await page.wait_for_timeout(2000)

        if await cmd.is_visible():
            await cmd.click()
        else:
            await page.mouse.click(1344, 194)

        await page.locator('[id^="thpage_"][id$="_ГруппаТовары"]').wait_for(timeout=35000)
        await page.wait_for_timeout(2000)

        # Dump all text, labels, inputs with "дат", "отгруз", "срок", "доставк"
        all_matches = await page.evaluate('''() => {
            return Array.from(document.querySelectorAll('*')).filter(e => {
                const b = e.getBoundingClientRect();
                const t = (e.innerText || e.value || e.id || '').toLowerCase();
                return b.width > 0 && b.height > 0 && (t.includes('отгруз') || t.includes('срок') || t.includes('достав'));
            }).map(e => ({
                id: e.id,
                tag: e.tagName,
                text: (e.innerText ? e.innerText.trim() : '').slice(0, 50),
                val: e.value || '',
                b: e.getBoundingClientRect()
            }));
        }''')
        for m in all_matches:
            print(f"Match: {m['tag']} [{m['id']}]: '{m['text']}' val='{m['val']}' at ({m['b']['x']:.0f}, {m['b']['y']:.0f})", flush=True)

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
