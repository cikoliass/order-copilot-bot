import asyncio
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def inspect_grid_cells():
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
            res = await page.evaluate("() => !document.querySelector('.splash, #splash') && !!document.querySelector('#themesCell_theme_3, .themeCell')")
            if res:
                break
        await page.wait_for_timeout(2000)

        # Open order creation
        await page.locator('#themesCell_theme_3, span:has-text("Продажи")').first.click()
        await page.wait_for_timeout(1500)
        await page.locator('#cmd_2_2_txt').click()
        await page.wait_for_timeout(4000)

        # Switch to Товары tab
        await page.locator('[id^="thpage_"][id$="_ГруппаТовары"]').click()
        await page.wait_for_timeout(1500)

        # Click Add button
        add_btn = await page.evaluate("""() => {
            const all = Array.from(document.querySelectorAll('*'));
            const b = all.find(e => e.innerText && e.innerText.trim() === 'Добавить' && e.getBoundingClientRect().top > 200 && e.getBoundingClientRect().top < 300);
            return b ? { x: b.getBoundingClientRect().x + b.getBoundingClientRect().width / 2, y: b.getBoundingClientRect().y + b.getBoundingClientRect().height / 2 } : { x: 282, y: 260 };
        }""")
        await page.mouse.click(add_btn['x'], add_btn['y'])
        await page.wait_for_timeout(1500)

        # Inspect all visible table cells in the order form
        grid_info = await page.evaluate("""() => {
            const table = document.querySelector('[id$="_Товары"]');
            const cells = Array.from(document.querySelectorAll('.gridBoxText, .gridCell, [class*="grid"]'));
            const visibleCells = cells
                .filter(c => {
                    const r = c.getBoundingClientRect();
                    return r.width > 20 && r.height > 10 && r.top > 250 && r.top < 450;
                })
                .map(c => {
                    const r = c.getBoundingClientRect();
                    return {
                        tag: c.tagName,
                        id: c.id,
                        className: c.className,
                        text: c.innerText?.trim(),
                        rect: { x: Math.round(r.x), y: Math.round(r.y), w: Math.round(r.width), h: Math.round(r.height) }
                    };
                });
            return visibleCells;
        }""")
        print('Visible grid cells count:', len(grid_info))
        for c in grid_info[:25]:
            print(c)

        await page.screenshot(path='towary_grid_inspect.png')
        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect_grid_cells())
