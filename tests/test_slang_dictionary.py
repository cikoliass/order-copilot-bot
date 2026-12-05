import pytest
from sqlalchemy import select
from app.core.database import UnmatchedTerm, async_session_factory, init_db
from app.services.matcher import CatalogMatcher
from app.services.schemas import MatchStatus, RawItem
from app.services.slang_dict import slang_dict


def _clear_slang_ram() -> None:
    slang_dict._global_slang.clear()
    slang_dict._tenant_slang.clear()
    slang_dict._client_slang.clear()


@pytest.mark.asyncio
async def test_slang_dictionary_auto_learns_and_persists_in_sqlite(monkeypatch):
    await init_db()
    _clear_slang_ram()

    m = CatalogMatcher()
    m.reload([
        {
            "sku_id": "SKU-SODA",
            "name": "Газировка сильногазированная 1л",
            "base_unit": "л",
            "price": 110.0,
            "aliases": ["газировка", "напиток сильногазированный"],
        },
    ])

    llm_calls = 0

    async def _fake_resolve(term: str):
        nonlocal llm_calls
        llm_calls += 1
        if term.strip().lower() == "шипучкатест":
            return "газировка"
        return None

    monkeypatch.setattr(slang_dict, "resolve_unknown_with_llm", _fake_resolve)

    # 1. Первый ввод «шипучкатест» в scope клиента -> LLM -> сохраняется строго в (dist_a, cp:1), НЕ глобально
    res1 = await m.match_order_async(
        [RawItem(raw_name="шипучкатест", quantity=2, unit="л")],
        distributor_id="dist_a",
        scope_key="cp:1",
    )
    assert len(res1) == 1
    assert res1[0].sku_id == "SKU-SODA"
    assert res1[0].status == MatchStatus.RECOGNIZED
    assert llm_calls == 1
    assert "шипучкатест" not in slang_dict._global_slang

    # 2. Очищаем RAM и загружаем словарь заново из SQLite (имитация рестарта)
    _clear_slang_ram()
    await slang_dict.load_from_db(seed_if_empty=False)
    hit = slang_dict.lookup("шипучкатест", distributor_id="dist_a", scope_key="cp:1")
    assert hit is not None and hit[0] == "газировка"

    # 3. Повторный ввод берётся из RAM без повторного вызова LLM
    res2 = await m.match_order_async(
        [RawItem(raw_name="шипучкатест", quantity=3, unit="л")],
        distributor_id="dist_a",
        scope_key="cp:1",
    )
    assert res2[0].sku_id == "SKU-SODA"
    assert llm_calls == 1

    # 4. Ослышка голосового «шипучкатэст» находится фонетически в том же scope
    res3 = await m.match_order_async(
        [RawItem(raw_name="шипучкатэст", quantity=5, unit="л")],
        distributor_id="dist_a",
        scope_key="cp:1",
    )
    assert res3[0].sku_id == "SKU-SODA"
    assert llm_calls == 1


@pytest.mark.asyncio
async def test_multitenant_isolation_between_distributors():
    await init_db()
    _clear_slang_ram()

    await slang_dict.learn(
        "фирменныйсоус",
        "Соус Барбекю Хайнц 1л",
        target_sku_id="SKU-DIST-A",
        distributor_id="dist_alpha",
        scope_key="cp:100",
        is_pinned=True,
    )

    # У Дистрибьютора Alpha клиент cp:100 видит привязку
    hit_a = slang_dict.lookup("фирменныйсоус", distributor_id="dist_alpha", scope_key="cp:100")
    assert hit_a == ("Соус Барбекю Хайнц 1л", "SKU-DIST-A")

    # У Дистрибьютора Beta нет протечки ни по точному, ни по fuzzy поиску
    assert slang_dict.lookup("фирменныйсоус", distributor_id="dist_beta", scope_key="cp:100") is None
    assert slang_dict.fuzzy_lookup("фирменныйсоус", distributor_id="dist_beta", scope_key="cp:100") is None


@pytest.mark.asyncio
async def test_misclick_protection_requires_two_clicks_when_confirmed():
    await init_db()
    _clear_slang_ram()

    # 1-й и 2-й клик по SKU-1 -> confirm_count становится 2
    assert await slang_dict.record_pick("сыртест", "Сыр Моцарелла 1кг", "SKU-1", distributor_id="dist_m", scope_key="cp:7")
    assert await slang_dict.record_pick("сыртест", "Сыр Моцарелла 1кг", "SKU-1", distributor_id="dist_m", scope_key="cp:7")
    assert slang_dict.lookup("сыртест", distributor_id="dist_m", scope_key="cp:7") == ("Сыр Моцарелла 1кг", "SKU-1")

    # Случайный мисклик по SKU-2 -> НЕ перезаписывает основной target_sku_id, уходит в pending
    promoted_first = await slang_dict.record_pick("сыртест", "Сыр Пармезан 1кг", "SKU-2", distributor_id="dist_m", scope_key="cp:7")
    assert promoted_first is False
    assert slang_dict.lookup("сыртест", distributor_id="dist_m", scope_key="cp:7") == ("Сыр Моцарелла 1кг", "SKU-1")

    # Повторный осознанный клик по SKU-2 -> перезаписывает основной target_sku_id
    promoted_second = await slang_dict.record_pick("сыртест", "Сыр Пармезан 1кг", "SKU-2", distributor_id="dist_m", scope_key="cp:7")
    assert promoted_second is True
    assert slang_dict.lookup("сыртест", distributor_id="dist_m", scope_key="cp:7") == ("Сыр Пармезан 1кг", "SKU-2")


@pytest.mark.asyncio
async def test_stale_sku_invalidation_and_unmatched_logging():
    await init_db()
    _clear_slang_ram()

    await slang_dict.learn(
        "исчезнувшийсыр",
        "Сыр Чеддер 1кг",
        target_sku_id="SKU-OLD-DELETED",
        distributor_id="dist_stale",
        scope_key="cp:9",
    )

    m = CatalogMatcher()
    m.reload([
        {
            "sku_id": "SKU-NEW-CHEDDAR",
            "name": "Сыр Чеддер 1кг",
            "base_unit": "кг",
            "price": 650.0,
            "aliases": ["чеддер"],
        },
    ])

    # Устаревший SKU-OLD-DELETED исчезает -> бот откатывается на текстовый поиск и очищает target_sku_id в RAM/БД
    res = await m.match_order_async(
        [RawItem(raw_name="исчезнувшийсыр", quantity=1, unit="кг")],
        distributor_id="dist_stale",
        scope_key="cp:9",
    )
    assert res[0].sku_id == "SKU-NEW-CHEDDAR"
    assert slang_dict.lookup("исчезнувшийсыр", distributor_id="dist_stale", scope_key="cp:9") == ("Сыр Чеддер 1кг", None)

    # Ненайденная фраза логируется в unmatched_terms
    res_nf = await m.match_order_async(
        [RawItem(raw_name="абракадабранесуществующая", quantity=1, unit="шт")],
        distributor_id="dist_stale",
        scope_key="cp:9",
    )
    assert res_nf[0].status == MatchStatus.NOT_FOUND
    async with async_session_factory() as session:
        row = (
            await session.execute(
                select(UnmatchedTerm).where(
                    UnmatchedTerm.distributor_id == "dist_stale",
                    UnmatchedTerm.raw_phrase == "абракадабранесуществующая",
                )
            )
        ).scalars().first()
        assert row is not None
        assert row.hit_count >= 1
