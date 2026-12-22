"""Pictures of the real board page at phone, tablet and desktop size, with the Chrome installed on this machine."""
import asyncio

SIZES = {"phone": (390, 844), "tablet": (1024, 768), "desktop": (1440, 900)}


class Photographer:
    def __init__(self):
        self.playwright = self.browser = None
        self.taken = []

    async def start(self):
        from playwright.async_api import async_playwright

        self.playwright = await async_playwright().start()
        self.browser = await self.playwright.chromium.launch(channel="chrome")

    async def take(self, url, stem):
        page = await self.browser.new_page()
        try:
            await page.goto(url)
            await asyncio.sleep(1)  # The page replays the scene over its socket and animates it in.
            for name, (width, height) in SIZES.items():
                await page.set_viewport_size({"width": width, "height": height})
                await asyncio.sleep(0.3)
                path = f"{stem}-{name}.png"
                await page.screenshot(path=path)
                self.taken.append(path)
        finally:
            await page.close()

    async def stop(self):
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
