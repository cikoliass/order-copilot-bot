import asyncio
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def inspect_element():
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
        await page.locator('#themesCell_theme_3, span:has-text("Продажи")').first.click()
        await page.wait_for_timeout(1500)
        await page.locator('#cmd_2_2_txt').click()
        await page.wait_for_timeout(4000)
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

        # F4
        await page.keyboard.press('F4')
        await page.wait_for_timeout(2000)
        await page.evaluate("""() => {
            const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
            const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
            if (!w) return;
            const btn = Array.from(w.querySelectorAll('*')).find(e => e.innerText && e.innerText.trim() === 'Выбрать');
            if (btn) btn.click();
        }""")
        await page.wait_for_timeout(2000)

        info = await page.evaluate("""() => {
            const el = document.elementFromPoint(1333, 334);
            const r = el ? el.getBoundingClientRect() : null;
            return {
                tag: el?.tagName,
                className: el?.className,
                id: el?.id,
                innerText: el?.innerText,
                rect: r ? { x: r.x, y: r.y, w: r.width, h: r.height } : null
            };
        }""")
        print('Element at point (1333, 334):', info)

        # Let's find where the row cells actually are in the DOM!
        row_cells = await page.evaluate("""() => {
            const gridContent = document.querySelector('#grid_form5_Товары');
            if (!gridContent) return [];
            // Find all elements inside gridContent that have text or are cells
            const all = Array.from(gridContent.querySelectorAll('.gridLine, .gridBox, .gridBoxText'));
            return all.map(e => ({
                className: e.className,
                text: e.innerText?.trim(),
                rect: e.getBoundingClientRect()
            })).filter(e => e.rect.top > 310 && e.rect.top < 380 && e.rect.width > 20);
        }""")
        print('Row cells count:', len(row_cells))
        for rc in row_cells[:15]:
            print(rc)

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect_element())
