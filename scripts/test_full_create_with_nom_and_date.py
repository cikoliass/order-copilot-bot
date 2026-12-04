import asyncio
from datetime import datetime, timedelta
import re
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def test():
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
        print('Opening order creation...', flush=True)
        await page.locator('#themesCell_theme_3, span:has-text("Продажи")').first.click()
        await page.wait_for_timeout(2000)
        await page.locator('#cmd_2_2_txt').click()
        await page.wait_for_timeout(4000)

        # 1. Fill Header
        print('Filling Organization: Торговый дом...', flush=True)
        org_inp = page.locator('input[id$="_Организация_i0"]')
        if await org_inp.count() > 0:
            await org_inp.click()
            await page.keyboard.press('Control+A')
            await page.keyboard.press('Backspace')
            await org_inp.press_sequentially('Торговый дом', delay=60)
            await page.wait_for_timeout(1000)
            await page.keyboard.press('ArrowDown')
            await page.keyboard.press('Enter')
            await page.wait_for_timeout(1000)

        print('Filling Client: Ассоль...', flush=True)
        p_inp = page.locator('input[id$="_Партнер_i0"]')
        await p_inp.click()
        await page.keyboard.press('Control+A')
        await page.keyboard.press('Backspace')
        await p_inp.press_sequentially('Ассоль', delay=60)
        await page.wait_for_timeout(1000)
        await page.keyboard.press('ArrowDown')
        await page.keyboard.press('Enter')
        await page.wait_for_timeout(1500)

        print('Filling Warehouse: Склад бытовой...', flush=True)
        wh_inp = page.locator('input[id$="_Склад_i0"]')
        if await wh_inp.count() > 0:
            await wh_inp.click()
            await page.keyboard.press('Control+A')
            await page.keyboard.press('Backspace')
            await wh_inp.press_sequentially('Склад бытовой', delay=60)
            await page.wait_for_timeout(1000)
            await page.keyboard.press('ArrowDown')
            await page.keyboard.press('Enter')
            await page.wait_for_timeout(1500)

        # 2. Switch to Товары tab
        print('Switching to Товары tab...', flush=True)
        await page.locator('[id^="thpage_"][id$="_ГруппаТовары"]').click()
        await page.wait_for_timeout(1500)

        # 3. Fill Shipment Date (Дата отгрузки)
        ship_date = (datetime.now() + timedelta(days=1)).strftime('%d.%m.%Y')
        print(f'Setting shipment date: {ship_date}...', flush=True)
        date_inp = page.locator('input[id$="_ДатаОтгрузки_i0"]')
        if await date_inp.count() > 0:
            await date_inp.click()
            await page.keyboard.press('Control+A')
            await page.keyboard.press('Backspace')
            await date_inp.press_sequentially(ship_date, delay=50)
            await page.keyboard.press('Enter')
            await page.wait_for_timeout(1000)
            print('Shipment date set successfully!', flush=True)

        # 4. Add product
        product_name = 'Картофель свежий мытый калиброванный 1кг'
        print(f'Adding product: {product_name}...', flush=True)

        # Click Add button on goods toolbar
        add_btn = await page.evaluate("""() => {
            const all = Array.from(document.querySelectorAll('*'));
            const b = all.find(e => e.innerText && e.innerText.trim() === 'Добавить' && e.getBoundingClientRect().top > 200 && e.getBoundingClientRect().top < 300);
            return b ? { x: b.getBoundingClientRect().x + b.getBoundingClientRect().width / 2, y: b.getBoundingClientRect().y + b.getBoundingClientRect().height / 2 } : { x: 282, y: 260 };
        }""")
        await page.mouse.click(add_btn['x'], add_btn['y'])
        await page.wait_for_timeout(1500)

        # Press F4 to open modal
        await page.keyboard.press('F4')
        await page.wait_for_timeout(2500)

        # Uncheck "Виды и свойства"
        await page.evaluate("""() => {
            const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
            const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
            if (!w) return;
            const cb = w.querySelector('[id$="_ИспользоватьФильтры"]');
            if (cb && cb.checked) { cb.click(); return; }
            const lbl = Array.from(w.querySelectorAll('*')).find(e => e.innerText && e.innerText.trim() === 'Виды и свойства');
            if (lbl) {
                const b = lbl.getBoundingClientRect();
                const el = document.elementFromPoint(b.x - 15, b.y + b.height / 2);
                if (el) el.click();
            }
        }""")
        await page.wait_for_timeout(1500)

        # Check if product is in modal
        picked = await page.evaluate("""(pname) => {
            const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
            const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
            if (!w) return null;
            const rows = Array.from(w.querySelectorAll('.gridBoxText'));
            let target = rows.find(r => r.innerText && r.innerText.toLowerCase().includes('картофель'));
            if (target) {
                const b = target.getBoundingClientRect();
                return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
            }
            return null;
        }""", product_name)

        if not picked:
            print('Product not in database! Clicking Создать in modal...', flush=True)
            create_btn = await page.evaluate("""() => {
                const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
                const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
                if (!w) return { x: 725, y: 227 };
                const btn = Array.from(w.querySelectorAll('*')).find(e => e.innerText && e.innerText.trim() === 'Создать' && e.getBoundingClientRect().width > 20);
                if (btn) {
                    const b = btn.getBoundingClientRect();
                    return { x: b.x + b.width/2, y: b.y + b.height/2 };
                }
                return { x: 725, y: 227 };
            }""")
            print('Clicking Создать at:', create_btn, flush=True)
            await page.mouse.click(create_btn['x'], create_btn['y'])
            await page.wait_for_timeout(3500)

            # Fill name in creation form
            print('Filling product name...', flush=True)
            name_input = page.locator('input[id$="_Наименование_i0"]').last
            await name_input.click()
            await page.keyboard.press('Control+A')
            await page.keyboard.press('Backspace')
            await name_input.press_sequentially(product_name, delay=40)
            await page.wait_for_timeout(500)

            # Save and close product form (button at x=160, y=147)
            print('Saving product (Записать и закрыть)...', flush=True)
            save_btn = page.locator('button:has-text("Записать и закрыть"), div:has-text("Записать и закрыть"), .pressBoxTitle:has-text("Записать и закрыть")').first
            if await save_btn.count() > 0:
                await save_btn.click()
            else:
                await page.mouse.click(160, 147)
            await page.wait_for_timeout(3500)

        # Select in modal
        print('Selecting product in modal...', flush=True)
        select_btn = await page.evaluate("""() => {
            const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
            const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
            if (!w) return { x: 635, y: 228 };
            const btn = Array.from(w.querySelectorAll('*')).find(e => e.innerText && e.innerText.trim() === 'Выбрать');
            if (btn) {
                const b = btn.getBoundingClientRect();
                return { x: b.x + b.width/2, y: b.y + b.height/2 };
            }
            return { x: 635, y: 228 };
        }""")
        await page.mouse.click(select_btn['x'], select_btn['y'])
        await page.wait_for_timeout(2500)

        # Enter quantity (5) and price (45)
        print('Setting quantity and price...', flush=True)
        await page.mouse.dblclick(1465, 334)
        await page.wait_for_timeout(500)
        qty_inp = page.locator('input[id$="_ТоварыКоличествоУпаковок_i0"]')
        try:
            await qty_inp.wait_for(timeout=3000)
            await qty_inp.press_sequentially('5', delay=50)
            for _ in range(3):
                await page.keyboard.press('Tab')
                await page.wait_for_timeout(200)
            await page.keyboard.type('45', delay=50)
            await page.keyboard.press('Enter')
            await page.wait_for_timeout(1000)
        except Exception as e:
            print('Qty/price error:', e, flush=True)

        # Click outside to commit row
        await page.mouse.click(500, 150)
        await page.wait_for_timeout(1000)

        # Save document (дискета at 413, 159)
        print('Saving document (Ctrl+S / diskette)...', flush=True)
        await page.mouse.click(413, 159)
        await page.wait_for_timeout(3500)

        doc_number = await page.evaluate(r"""() => {
            const numEl = document.querySelector('input[id$="_Номер_i0"]');
            if (numEl && numEl.value && numEl.value.trim().length > 0) return numEl.value.trim();
            const all = Array.from(document.querySelectorAll('*'));
            const num = all.find(e => e.innerText && /[A-Za-zА-Яа-я0-9]{2,4}-\d{6}/.test(e.innerText));
            if (num) {
                const m = num.innerText.match(/[A-Za-zА-Яа-я0-9]{2,4}-\d{6}/);
                if (m) return m[0];
            }
            return null;
        }""")
        print(f'Document number assigned: {doc_number}', flush=True)

        # Post and close (Провести и закрыть at 309, 159)
        print('Posting and closing document (Провести и закрыть)...', flush=True)
        await page.mouse.click(309, 159)
        await page.wait_for_timeout(5000)

        await page.screenshot(path="order_created_successfully.png")
        print('Done! Saved order_created_successfully.png', flush=True)
        await browser.close()

if __name__ == '__main__':
    asyncio.run(test())
