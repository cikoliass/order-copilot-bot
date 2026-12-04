import asyncio
import os
import sys
sys.path.insert(0, os.path.abspath("."))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

ONEC_WEB_URL, ONEC_USER, ONEC_PASS = get_1c_web_credentials()

async def inspect_import():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={'width': 1920, 'height': 1080})
        await page.goto(ONEC_WEB_URL, timeout=60000)
        await page.locator('input[name="openid.auth.user"]').fill(ONEC_USER)
        await page.locator('input[name="openid.auth.pwd"]').fill(ONEC_PASS)
        await page.locator('input[type="submit"]').click()
        for _ in range(25):
            await page.wait_for_timeout(1000)
            c = await page.content()
            if 'Бот заказов' in c or 'Начальная страница' in c: break
        await page.wait_for_timeout(3000)
        await page.evaluate("() => { document.getElementById('preloader')?.remove(); }")

        # Click НСИ и администрирование
        nsi_rect = await page.evaluate('''() => {
            const all = Array.from(document.querySelectorAll('*'));
            const el = all.find(e => e.innerText && e.innerText.trim() === 'НСИ и администрирование' && e.getBoundingClientRect().x < 150);
            return el ? { x: el.getBoundingClientRect().x + el.getBoundingClientRect().width / 2, y: el.getBoundingClientRect().y + el.getBoundingClientRect().height / 2 } : { x: 108, y: 360 };
        }''')
        await page.mouse.click(nsi_rect["x"], nsi_rect["y"])
        await page.wait_for_timeout(2000)

        # Click "Номенклатура"
        nom_btn = page.locator('span:has-text("Номенклатура")').first
        await nom_btn.click()
        await page.wait_for_timeout(4000)
        await page.screenshot(path="import_01_nom_opened.png")

        # Find "Загрузить из внешнего файла" button or menu
        imp_btn = await page.evaluate('''() => {
            const all = Array.from(document.querySelectorAll('*'));
            const el = all.find(e => (e.title && e.title.includes('внешнего файла')) || (e.innerText && e.innerText.includes('внешнего файла')));
            if (el) {
                const b = el.getBoundingClientRect();
                return { x: b.x + b.width / 2, y: b.y + b.height / 2, title: el.title, text: el.innerText };
            }
            return null;
        }''')
        print("Import btn info:", imp_btn, flush=True)

        if not imp_btn:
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
            print("More btn info:", more_btn, flush=True)
            if more_btn:
                await page.mouse.click(more_btn["x"], more_btn["y"])
                await page.wait_for_timeout(1500)
                await page.screenshot(path="import_02_more_menu.png")
                # find "Загрузить из внешнего файла" in menu
                menu_item = await page.evaluate('''() => {
                    const all = Array.from(document.querySelectorAll('.submenuText, span, div, a'));
                    const el = all.find(e => e.innerText && e.innerText.includes('внешнего файла'));
                    if (el) {
                        const b = el.getBoundingClientRect();
                        return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
                    }
                    return null;
                }''')
                print("Menu item info:", menu_item, flush=True)
                if menu_item:
                    await page.mouse.click(menu_item["x"], menu_item["y"])
                    await page.wait_for_timeout(4000)
                    await page.screenshot(path="import_03_wizard.png")

        await browser.close()

if __name__ == '__main__':
    asyncio.run(inspect_import())
