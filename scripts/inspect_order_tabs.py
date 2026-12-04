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

        # Find all tab buttons
        tabs = await page.evaluate('''() => {
            return Array.from(document.querySelectorAll('[id^="thpage_"]')).map(e => ({
                id: e.id,
                text: e.innerText ? e.innerText.trim() : '',
                b: e.getBoundingClientRect()
            }));
        }''')
        print("TABS:", tabs, flush=True)

        for tab in tabs:
            if tab['text']:
                print(f"--- Tab: {tab['text']} ---", flush=True)
                await page.mouse.click(tab['b']['x'] + tab['b']['width']/2, tab['b']['y'] + tab['b']['height']/2)
                await page.wait_for_timeout(1500)
                labels = await page.evaluate('''() => {
                    return Array.from(document.querySelectorAll('label, .ellipsis, input, select')).filter(e => {
                        const b = e.getBoundingClientRect();
                        return b.width > 0 && b.height > 0 && b.top > 200 && b.top < 600 && b.left > 200 && b.left < 1400;
                    }).map(e => ({
                        tag: e.tagName,
                        id: e.id,
                        text: e.innerText ? e.innerText.trim() : '',
                        val: e.value || '',
                        b: e.getBoundingClientRect()
                    })).filter(e => (e.text && e.text.length > 0) || (e.id && e.id.includes('_')));
                }''')
                for l in labels:
                    t = l['text'] or l['id'] or l['val']
                    print(f"  {l['tag']} [{l['id']}]: {t} at ({l['b']['x']:.0f}, {l['b']['y']:.0f})", flush=True)

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect())
