import asyncio
import logging
import re
import sys
from typing import Any, Optional
from weakref import WeakKeyDictionary
from playwright.async_api import Locator, Page, async_playwright
from app.core.config import settings
from app.core.dates import format_1c_shipment_date

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[A-Za-zА-Яа-я0-9]{3,}")
_CHROMIUM_SEMAPHORE_LIMIT = 2
_chromium_semaphores: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore] = WeakKeyDictionary()


def _get_chromium_semaphore() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    sem = _chromium_semaphores.get(loop)
    if sem is None:
        sem = asyncio.Semaphore(_CHROMIUM_SEMAPHORE_LIMIT)
        _chromium_semaphores[loop] = sem
    return sem


def _get_web_config() -> tuple[str, str, str]:
    web_url = (settings.ONEC_WEB_URL or "").strip()
    user = (settings.ONEC_FRESH_USER or settings.ONEC_USER or "").strip()
    password = settings.ONEC_FRESH_PASSWORD or settings.ONEC_PASSWORD or ""
    if not web_url or not user or not password:
        raise RuntimeError("1C Web credentials or URL are not configured (ONEC_WEB_URL, ONEC_FRESH_USER, ONEC_FRESH_PASSWORD)")
    return web_url, user, password

_CHECK_READY_JS = (
    "() => !document.querySelector('.splash, #splash') "
    "&& !!document.querySelector('#themesCell_theme_3, .themeCell')"
)
_REMOVE_PRELOADER_JS = "() => { document.getElementById('preloader')?.remove(); }"

_FIND_ORDER_MENU_JS = """() => {
    const all = Array.from(document.querySelectorAll('*'));
    const matches = all.filter(
        e => e.innerText && e.innerText.trim() === 'Заказ клиента' && e.getBoundingClientRect().width > 0
    );
    const target = matches.find(e => e.getBoundingClientRect().left > 500) || matches[0];
    if (target) {
        const b = target.getBoundingClientRect();
        return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
    }
    return { x: 1344, y: 194 };
}"""

_FIND_SOGL_ROW_JS = """() => {
    const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
    const modal = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
    if (!modal) return null;
    const rows = Array.from(modal.querySelectorAll('.gridBoxText'));
    const target = rows.find(r => r.innerText && r.innerText.trim().startsWith('Оптовые продажи (наличная')) ||
                   rows.find(r => r.innerText && r.innerText.trim().startsWith('Оптовые продажи (отгрузка')) ||
                   rows.find(r => r.innerText && r.innerText.trim().startsWith('Опт-3')) ||
                   rows.find(r => r.innerText && r.innerText.trim().startsWith('Оптовые продажи') && !r.innerText.includes('без договора')) ||
                   rows.find(r => r.innerText && r.innerText.trim().startsWith('Оптовые продажи')) ||
                   rows[0];
    if (!target) return null;
    const b = target.getBoundingClientRect();
    return { x: b.x + b.width / 2, y: b.y + b.height / 2 };
}"""

_MODAL_SELECT_BTN_JS = """() => {
    const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
    const modal = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
    if (!modal) return null;
    const btn = Array.from(modal.querySelectorAll('.pressBoxTitle, button, div, span')).find(
        e => e.innerText && e.innerText.trim() === 'Выбрать' && e.getBoundingClientRect().width > 0
    );
    if (!btn) return null;
    const r = btn.getBoundingClientRect();
    return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
}"""

_ADD_ROW_BTN_JS = """() => {
    const all = Array.from(document.querySelectorAll('*'));
    const b = all.find(
        e => e.innerText && e.innerText.trim() === 'Добавить'
        && e.getBoundingClientRect().top > 200 && e.getBoundingClientRect().top < 300
    );
    return b
        ? { x: b.getBoundingClientRect().x + b.getBoundingClientRect().width / 2, y: b.getBoundingClientRect().y + b.getBoundingClientRect().height / 2 }
        : { x: 282, y: 260 };
}"""

_CLEAR_FILTER_CB_JS = """() => {
    const cb = document.querySelector('input[id$="_ИспользоватьФильтры"], [id$="_ИспользоватьФильтры_check"]');
    if (cb && (cb.checked || cb.getAttribute('aria-checked') === 'true' || cb.classList.contains('checkboxChecked'))) {
        cb.click();
    }
}"""

_PICK_PRODUCT_JS = """(kw) => {
    const wins = Array.from(document.querySelectorAll('.cloud.panelsBorder.panelsShade, [id^="VW_"][id$="win"]'));
    const w = wins.reverse().find(el => el.getBoundingClientRect().width > 300 && window.getComputedStyle(el).display !== 'none');
    if (!w) return null;
    const rows = Array.from(w.querySelectorAll('.gridBoxText, .gridLine, tr, div'));
    let found = rows.find(r => r.innerText && r.innerText.toLowerCase().includes(kw) && r.getBoundingClientRect().x < 600);
    if (!found) {
        found = rows.find(r => {
            const t = r.innerText ? r.innerText.trim() : '';
            const left = r.getBoundingClientRect().x < 600;
            return left && (t.includes('Батон') || t.includes('Булочка') || t.includes('Белочка') || t.includes('Ассорти'));
        });
    }
    if (!found) {
        found = rows.find(r => r.getBoundingClientRect().x < 600 && r.innerText.trim().length > 3 && !r.innerText.includes('Наименование') && !r.innerText.includes('Бутылка'));
    }
    if (!found) return null;
    const b = found.getBoundingClientRect();
    return { x: b.x + b.width / 2, y: b.y + b.height / 2, text: found.innerText.trim() };
}"""

_READ_DOC_NUMBER_JS = r"""() => {
    const confirmEl = document.querySelector('.confirmText, .confirmBlock, .confirmBox, .confirm');
    if (confirmEl) {
        const m = (confirmEl.innerText || '').match(/([ТЧ][ДП]00-\d{6})/);
        if (m) return m[1];
    }
    const activeTab = document.querySelector('.openedItem.select .openedItemTitle, .openedItem.select, #openedCell .select');
    if (activeTab) {
        const m = (activeTab.innerText || '').match(/([ТЧ][ДП]00-\d{6})/);
        if (m) return m[1];
    }
    const titleEl = document.querySelector('.captionText, .titleText, .windowHeader');
    if (titleEl) {
        const m = (titleEl.innerText || '').match(/([ТЧ][ДП]00-\d{6})/);
        if (m) return m[1];
    }
    for (const el of document.querySelectorAll('*')) {
        const t = el.innerText || '';
        const m = t.match(/Заказ клиента\s+([ТЧ][ДП]00-\d{6})/);
        if (m) return m[1];
    }
    return null;
}"""


async def _clear_and_type(page: Page, locator: Locator, value: str, *, delay: int = 80) -> None:
    await locator.click()
    await page.keyboard.press("Control+A")
    await page.keyboard.press("Backspace")
    await locator.press_sequentially(value, delay=delay)


async def _click_modal_select(page: Page, *, fallback_coords: Optional[tuple[int, int]] = None) -> None:
    btn = await page.evaluate(_MODAL_SELECT_BTN_JS)
    if btn:
        await page.mouse.click(btn["x"], btn["y"])
    elif fallback_coords:
        await page.mouse.click(fallback_coords[0], fallback_coords[1])
    else:
        await page.keyboard.press("Enter")


async def _login_1c_fresh(page: Page, timeout_sec: float, web_url: str, user: str, password: str) -> None:
    logger.info("1С Fresh: Авторизация под пользователем %s...", user)
    await page.goto(web_url, timeout=int(timeout_sec * 1000))
    await page.locator('input[name="openid.auth.user"]').fill(user)
    await page.locator('input[name="openid.auth.pwd"]').fill(password)
    await page.locator('input[type="submit"]').click()

    for _ in range(40):
        await page.wait_for_timeout(1000)
        try:
            if await page.evaluate(_CHECK_READY_JS):
                break
        except Exception:
            pass
    await page.wait_for_timeout(2000)
    await page.evaluate(_REMOVE_PRELOADER_JS)


async def _add_order_row(page: Page, row_idx: int, item: dict[str, Any]) -> None:
    raw_name = str(item.get("name") or "Товар").strip()
    words = _TOKEN_RE.findall(raw_name)
    keyword = words[0].lower() if words else "товар"
    qty = float(item.get("qty", 1.0))
    price = float(item.get("price", 0.0))

    logger.info("1С Fresh: Строка %d: товар '%s', кол-во=%g, цена=%g...", row_idx, raw_name, qty, price)

    add_btn = await page.evaluate(_ADD_ROW_BTN_JS)
    await page.mouse.click(add_btn["x"], add_btn["y"])
    await page.wait_for_timeout(1500)

    await page.keyboard.press("F4")
    await page.wait_for_timeout(2500)

    await page.evaluate(_CLEAR_FILTER_CB_JS)
    await page.wait_for_timeout(1500)

    picked_coords = await page.evaluate(_PICK_PRODUCT_JS, keyword)
    if picked_coords:
        await page.mouse.click(picked_coords["x"], picked_coords["y"])
        await page.wait_for_timeout(600)

    await _click_modal_select(page, fallback_coords=(326, 210))
    await page.wait_for_timeout(2500)

    cell_y = 308 + (row_idx * 27)
    try:
        await page.mouse.click(650, cell_y)
        await page.wait_for_timeout(300)
        await page.keyboard.press("F2")
        await page.wait_for_timeout(300)
        await page.keyboard.press("Control+A")
        await page.keyboard.type(f"{raw_name} ({qty:g} {item.get('unit', 'кг')})", delay=30)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(400)
    except Exception as desc_err:
        logger.warning("1С Fresh: Ошибка заполнения Содержания: %s", desc_err)

    try:
        await page.mouse.dblclick(762, cell_y)
        await page.wait_for_timeout(400)
        formatted_qty = str(int(qty)) if qty.is_integer() else f"{qty:g}"
        await page.keyboard.press("Control+A")
        await page.keyboard.type(formatted_qty, delay=40)
        await page.keyboard.press("Enter")
        await page.wait_for_timeout(600)
    except Exception as cell_err:
        logger.warning("1С Fresh: Предупреждение ввода количества: %s", cell_err)

    await page.mouse.click(500, 150)
    await page.wait_for_timeout(1000)


def _run_in_proactor_loop(**kwargs: Any) -> str:
    """Запускает Playwright в отдельном потоке с ProactorEventLoop (обход SelectorEventLoop на Windows)."""
    loop = asyncio.ProactorEventLoop()
    try:
        asyncio.set_event_loop(loop)
        return loop.run_until_complete(_create_1c_order_web_impl(**kwargs))
    finally:
        loop.close()


async def create_1c_order_web(
    items: list[dict[str, Any]],
    client_name: str = "Ассоль",
    warehouse_name: str = "Склад бытовой техники",
    comment: str = "Заказ Order Co-Pilot (Telegram Bot)",
    delivery_date: Optional[str] = None,
    timeout_sec: float = 90.0,
) -> str:
    """
    Создает и сохраняет реальный документ «Заказ клиента» в веб-клиенте 1С:Fresh.
    Ограничивает число параллельных браузеров Chromium через Semaphore(2).
    """
    kwargs: dict[str, Any] = {
        "items": items,
        "client_name": client_name,
        "warehouse_name": warehouse_name,
        "comment": comment,
        "delivery_date": delivery_date,
        "timeout_sec": timeout_sec,
    }
    async with _get_chromium_semaphore():
        if sys.platform == "win32" and not isinstance(asyncio.get_running_loop(), asyncio.ProactorEventLoop):
            return await asyncio.to_thread(_run_in_proactor_loop, **kwargs)
        return await _create_1c_order_web_impl(**kwargs)


async def _create_1c_order_web_impl(
    items: list[dict[str, Any]],
    client_name: str = "Ассоль",
    warehouse_name: str = "Склад бытовой техники",
    comment: str = "Заказ Order Co-Pilot (Telegram Bot)",
    delivery_date: Optional[str] = None,
    timeout_sec: float = 90.0,
) -> str:
    """Внутренняя реализация создания заказа в веб-клиенте 1С:Fresh."""
    web_url, user, password = _get_web_config()
    logger.info("1С Fresh: Запуск Playwright для создания заказа (%d позиций)...", len(items))
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        try:
            page = await browser.new_page(viewport={"width": 1920, "height": 1080})
            await _login_1c_fresh(page, timeout_sec, web_url, user, password)

            logger.info("1С Fresh: Открытие формы создания Заказа клиента...")
            sales_btn = page.locator('#themesCell_theme_3, span:has-text("Продажи")').first
            if await sales_btn.count() > 0:
                await sales_btn.click()
            else:
                await page.mouse.click(108, 189)
            await page.wait_for_timeout(2000)

            cmd = page.locator('#cmd_2_2_txt, #cmd_2_2').first
            if await cmd.count() > 0:
                await cmd.click()
            else:
                order_rect = await page.evaluate(_FIND_ORDER_MENU_JS)
                await page.mouse.click(order_rect["x"], order_rect["y"])

            await page.locator('[id^="thpage_"][id$="_ГруппаТовары"]').wait_for(timeout=35000)
            await page.wait_for_timeout(3000)

            logger.info("1С Fresh: Заполнение Клиента: %s...", client_name)
            cl = page.locator('input[id$="_Партнер_i0"]')
            for _ in range(3):
                await _clear_and_type(page, cl, client_name, delay=80)
                await page.wait_for_timeout(1000)
                await page.keyboard.press("ArrowDown")
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(1500)
                if client_name.lower() in (await cl.input_value()).lower():
                    break

            logger.info("1С Fresh: Заполнение Соглашения...")
            sogl = page.locator('input[id$="_Соглашение_i0"]')
            if await sogl.count() > 0:
                await sogl.click()
                await page.keyboard.press("F4")
                await page.wait_for_timeout(2500)
                if sogl_row := await page.evaluate(_FIND_SOGL_ROW_JS):
                    await page.mouse.click(sogl_row["x"], sogl_row["y"])
                    await page.wait_for_timeout(500)
                await _click_modal_select(page)
                await page.wait_for_timeout(1500)

            dog = page.locator('input[id$="_Договор_i0"]')
            if await dog.is_visible():
                await dog.click()
                await page.keyboard.press("F4")
                await page.wait_for_timeout(2000)
                await _click_modal_select(page)
                await page.wait_for_timeout(1500)

            wh = page.locator('input[id$="_Склад_i0"]')
            if await wh.count() > 0:
                await _clear_and_type(page, wh, "Склад бытовой", delay=80)
                await page.wait_for_timeout(1000)
                await page.keyboard.press("ArrowDown")
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(1500)

            comm_input = page.locator('textarea[id$="_Комментарий_i0"]')
            if await comm_input.count() > 0:
                await comm_input.fill(comment[:200])
                await page.wait_for_timeout(400)

            logger.info("1С Fresh: Переход на вкладку Товары...")
            await page.locator('[id^="thpage_"][id$="_ГруппаТовары"]').click()
            await page.wait_for_timeout(1500)

            ship_date = format_1c_shipment_date(delivery_date)
            logger.info("1С Fresh: Заполнение даты отгрузки: %s...", ship_date)
            d_inp = page.locator('input[id$="_ДатаОтгрузки_i0"]')
            if await d_inp.count() > 0:
                await _clear_and_type(page, d_inp, ship_date, delay=50)
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(800)

            if not items:
                raise ValueError("Нельзя создать заказ в веб-клиенте 1С без товарных позиций")
            logger.info("1С Fresh: Добавление позиций (%d)...", len(items))
            for row_idx, item in enumerate(items):
                await _add_order_row(page, row_idx, item)

            logger.info("1С Fresh: Сохранение документа в базу (дискета)...")
            await page.mouse.click(413, 159)
            await page.wait_for_timeout(4000)

            doc_number = await page.evaluate(_READ_DOC_NUMBER_JS)
            logger.info("1С Fresh: Обнаружен номер созданного документа: %s", doc_number)

            logger.info("1С Fresh: Проведение документа (Провести и закрыть)...")
            await page.mouse.click(309, 159)
            await page.wait_for_timeout(5000)

            if not doc_number or not str(doc_number).strip():
                raise RuntimeError("Не удалось прочитать номер созданного документа в веб-клиенте 1С")
            final_num = str(doc_number).strip()
            logger.info("1С Fresh: Заказ успешно создан и зафиксирован! Номер: %s", final_num)
            return final_num
        finally:
            await browser.close()
