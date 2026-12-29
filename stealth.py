"""Khởi tạo trình duyệt Playwright với các kỹ thuật stealth cơ bản.

Đây chỉ là lớp bảo vệ nền tảng (ẩn `navigator.webdriver`, UA đồng bộ phiên bản
Chromium, locale/timezone nhất quán...). Không đảm bảo qua mọi hệ thống chống bot.
"""
from __future__ import annotations

import re
from typing import Optional

from playwright.async_api import Browser, BrowserContext, Playwright

LAUNCH_ARGS = [
    "--disable-blink-features=AutomationControlled",
    "--no-default-browser-check",
    "--disable-infobars",
    "--lang=vi-VN",
]

STEALTH_JS = r"""
(() => {
  try { Object.defineProperty(navigator, 'webdriver', { get: () => undefined }); } catch (e) {}
  try {
    Object.defineProperty(navigator, 'languages', { get: () => ['vi-VN', 'vi', 'en-US', 'en'] });
  } catch (e) {}
  try {
    Object.defineProperty(navigator, 'plugins', {
      get: () => [1, 2, 3, 4, 5].map(i => ({ name: 'Plugin ' + i, filename: 'plugin' + i + '.dll' })),
    });
  } catch (e) {}
  try { if (!window.chrome) { window.chrome = { runtime: {}, app: {}, csi: () => ({}), loadTimes: () => ({}) }; } } catch (e) {}
  try {
    const orig = window.navigator.permissions && window.navigator.permissions.query;
    if (orig) {
      window.navigator.permissions.query = (p) =>
        p && p.name === 'notifications'
          ? Promise.resolve({ state: Notification.permission, onchange: null })
          : orig.call(window.navigator.permissions, p);
    }
  } catch (e) {}
})();
"""


async def launch_browser(
    pw: Playwright,
    headless: bool = True,
    channel: Optional[str] = None,
    slow_mo: int = 0,
) -> Browser:
    """Mở Chromium. `channel="chrome"` dùng Google Chrome cài sẵn nếu có."""
    return await pw.chromium.launch(
        headless=headless, args=LAUNCH_ARGS, channel=channel, slow_mo=slow_mo
    )


def _user_agent_for(browser: Browser) -> str:
    major = re.match(r"(\d+)", browser.version or "")
    ver = f"{major.group(1)}.0.0.0" if major else "126.0.0.0"
    return (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        f"(KHTML, like Gecko) Chrome/{ver} Safari/537.36"
    )


async def new_stealth_context(
    browser: Browser,
    locale: str = "vi-VN",
    timezone_id: str = "Asia/Ho_Chi_Minh",
    viewport: Optional[dict] = None,
    storage_state: Optional[str] = None,
) -> BrowserContext:
    context = await browser.new_context(
        user_agent=_user_agent_for(browser),
        locale=locale,
        timezone_id=timezone_id,
        viewport=viewport or {"width": 1366, "height": 820},
        storage_state=storage_state,
        java_script_enabled=True,
    )
    await context.add_init_script(STEALTH_JS)
    return context
