import asyncio
import os
import sys
sys.path.insert(0, os.path.abspath('.'))
from playwright.async_api import async_playwright
from scripts._config import get_1c_web_credentials

async def run():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page(viewport={'width': 1920, 'height': 1080})
        web_url, user, password = get_1c_web_credentials()
        await page.goto(web_url, timeout=60000)
        await page.locator('input[name="openid.auth.user"]').fill(user)
        await page.locator('input[name="openid.auth.pwd"]').fill(password)
        await page.locator('input[type="submit"]').click()
        for _ in range(25):
            await page.wait_for_timeout(1000)
            c = await page.content()
            if 'Бот заказов' in c or 'Начальная страница' in c: break
        await page.wait_for_timeout(4000)
        await page.evaluate("() => { document.getElementById('preloader')?.remove(); }")

        # Click НСИ и администрирование by text
        nsi_coords = await page.evaluate('''() => {
            const all = Array.from(document.querySelectorAll('*'));
            const el = all.find(e => e.innerText && e.innerText.includes('НСИ и администрирование') && e.getBoundingClientRect().width > 0);
            if (el) {
                const b = el.getBoundingClientRect();
                return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
            }
            return null;
        }''')
        print('NSI coords:', nsi_coords, flush=True)
        if nsi_coords:
            await page.mouse.click(nsi_coords['x'], nsi_coords['y'])
        else:
            await page.mouse.click(100, 385)
        await page.wait_for_timeout(2500)

        # Click Номенклатура
        nom = await page.evaluate('''() => {
            const all = Array.from(document.querySelectorAll('*'));
            const el = all.find(e => e.innerText && e.innerText.trim() === 'Номенклатура' && e.getBoundingClientRect().x > 150 && e.getBoundingClientRect().width > 0);
            if (el) {
                const b = el.getBoundingClientRect();
                return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
            }
            return null;
        }''')
        print('Nom coords:', nom, flush=True)
        if nom:
            await page.mouse.click(nom['x'], nom['y'])
            await page.wait_for_timeout(4000)

            # Find 'Еще' near x=1414, y=167
            mores = await page.evaluate('''() => {
                return Array.from(document.querySelectorAll('*'))
                    .filter(e => e.innerText && e.innerText.trim() === 'Еще' && e.getBoundingClientRect().width > 0)
                    .map(e => {
                        const b = e.getBoundingClientRect();
                        return { x: b.x + b.width/2, y: b.y + b.height/2, w: b.width, h: b.height, left: b.left, top: b.top };
                    });
            }''')
            print('Mores:', mores, flush=True)
            if mores:
                await page.mouse.click(mores[0]['x'], mores[0]['y'])
                await page.wait_for_timeout(2000)
                items = await page.evaluate('''() => {
                    const els = Array.from(document.querySelectorAll('*'));
                    return els
                        .filter(e => {
                            const b = e.getBoundingClientRect();
                            return b.width > 0 && b.height > 0 && b.top > 150 && b.left > 1000 && e.innerText;
                        })
                        .map(e => ({ text: e.innerText.trim(), x: e.getBoundingClientRect().x + e.getBoundingClientRect().width/2, y: e.getBoundingClientRect().y + e.getBoundingClientRect().height/2 }))
                        .filter(i => i.text.length > 0 && !i.text.includes('\\n'));
                }''')
                for item in items:
                    print(f"Item: {item['text']} at ({item['x']}, {item['y']})", flush=True)
                await page.screenshot(path='nom_more_menu.png')
        await browser.close()

if __name__ == '__main__':
    asyncio.run(run())
