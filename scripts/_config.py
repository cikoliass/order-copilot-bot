from app.core.config import settings


def get_1c_web_credentials() -> tuple[str, str, str]:
    """Возвращает (web_url, user, password) из настроек окружения без хардкода в скриптах."""
    web_url = (settings.ONEC_WEB_URL or "").strip()
    user = (settings.ONEC_FRESH_USER or settings.ONEC_USER or "").strip()
    password = settings.ONEC_FRESH_PASSWORD or settings.ONEC_PASSWORD or ""
    if not web_url or not user or not password:
        raise RuntimeError(
            "1C Web credentials are not set. Configure ONEC_WEB_URL, ONEC_FRESH_USER, ONEC_FRESH_PASSWORD in .env"
        )
    return web_url, user, password


def get_1c_odata_credentials() -> tuple[str, tuple[str, str]]:
    """Возвращает (odata_url, (user, password)) из настроек окружения без хардкода в скриптах."""
    odata_url = (settings.ONEC_ODATA_URL or "").strip()
    user = (settings.ONEC_FRESH_USER or settings.ONEC_USER or "").strip()
    password = settings.ONEC_FRESH_PASSWORD or settings.ONEC_PASSWORD or ""
    if not odata_url or not user or not password:
        raise RuntimeError(
            "1C OData credentials are not set. Configure ONEC_ODATA_URL, ONEC_FRESH_USER, ONEC_FRESH_PASSWORD in .env"
        )
    if not odata_url.endswith("/"):
        odata_url += "/"
    return odata_url, (user, password)
