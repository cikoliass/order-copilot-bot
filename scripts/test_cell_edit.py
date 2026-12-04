import asyncio
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def test_cell_edit():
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

        # F4 to open modal
        await page.keyboard.press('F4')
        await page.wait_for_timeout(2000)

        # Click Select on whatever item is there just to populate the row
        await page.evaluate("""() => {
            const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
            const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
            if (!w) return;
            const btn = Array.from(w.querySelectorAll('*')).find(e => e.innerText && e.innerText.trim() === 'Выбрать');
            if (btn) btn.click();
        }""")
        await page.wait_for_timeout(2000)

        # Now double click on Quantity column at x=1333, y=334
        print('Double clicking at (1333, 334)...')
        await page.mouse.dblclick(1333, 334)
        await page.wait_for_timeout(800)

        qty_inp = page.locator('input[id$="_ТоварыКоличествоУпаковок_i0"]')
        is_vis = await qty_inp.is_visible()
        print('Is qty_inp visible?', is_vis)
        if is_vis:
            await qty_inp.press_sequentially('12.5', delay=50)
            await page.keyboard.press('Enter')
            print('Quantity 12.5 entered successfully!')

        # Now double click on Price column at x=1826, y=334
        print('Double clicking at (1826, 334)...')
        await page.mouse.dblclick(1826, 334)
        await page.wait_for_timeout(800)

        price_inp = page.locator('input[id$="_ТоварыЦена_i0"]')
        is_price_vis = await price_inp.is_visible()
        print('Is price_inp visible?', is_price_vis)
        if is_price_vis:
            await price_inp.press_sequentially('250', delay=50)
            await page.keyboard.press('Enter')
            print('Price 250 entered successfully!')

        await page.screenshot(path='cell_edit_success.png')
        await browser.close()

if __name__ == '__main__':
    asyncio.run(test_cell_edit())
