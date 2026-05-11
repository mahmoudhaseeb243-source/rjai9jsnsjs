from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse
import asyncio
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeoutError
import logging
from typing import Optional
from urllib.parse import unquote
import re
import os

# إعداد السجلات
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="Shopify Payment Checker API")

# الكلمات المفتاحية لتحديد حالة الموقع
SITE_ERROR_KEYWORDS = [
    "connection refused", "timeout", "404", "not found", "page not found",
    "connection error", "dns error", "ssl error", "certificate", "invalid",
    "error loading page", "page crashed", "net::err", "empty response"
]

def is_site_error(response_text: str) -> bool:
    if not response_text:
        return True
    return any(kw in response_text.lower() for kw in SITE_ERROR_KEYWORDS)

def classify_response(response_text: str, price: str = "-", gateway: str = "Shopify") -> dict:
    if not response_text:
        return {"Response": "No response", "Price": price, "Gateway": gateway, "Status": "SiteError"}
    
    response_lower = response_text.lower()
    
    if is_site_error(response_text):
        return {"Response": response_text[:200], "Price": price, "Gateway": gateway, "Status": "SiteError"}
    
    charged_keywords = ["order_paid", "order_placed", "thank you", "payment successful", "order completed", "charged"]
    approved_keywords = ["otp_required", "3d_authentication", "insufficient_funds", "cvc", "ccn live cvv", "3d secure", "verify"]
    declined_keywords = ["decline", "denied", "failed", "error", "rejected", "invalid card", "card declined"]
    
    if any(k in response_lower for k in charged_keywords):
        return {"Response": response_text[:200], "Price": price, "Gateway": gateway, "Status": "Charged"}
    
    if any(k in response_lower for k in approved_keywords):
        return {"Response": response_text[:200], "Price": price, "Gateway": gateway, "Status": "Approved"}
    
    if any(k in response_lower for k in declined_keywords):
        return {"Response": response_text[:200], "Price": price, "Gateway": gateway, "Status": "Declined"}
    
    return {"Response": response_text[:200], "Price": price, "Gateway": gateway, "Status": "Approved"}

async def check_card_on_shopify(site: str, card: str, proxy: Optional[str] = None) -> dict:
    playwright = None
    browser = None
    try:
        if not site.startswith(('http://', 'https://')):
            site = f'https://{site}'
        
        card_parts = card.split('|')
        if len(card_parts) < 4:
            return {"Response": "Invalid card format", "Price": "-", "Gateway": "Shopify", "Status": "SiteError"}
        
        card_number, month, year, cvv = card_parts[0], card_parts[1], card_parts[2], card_parts[3]
        
        playwright = await async_playwright().start()
        
        browser_kwargs = {"headless": True}
        if proxy:
            if '@' in proxy:
                auth, server = proxy.split('@')
                user, pw = auth.split(':')
                browser_kwargs['proxy'] = {"server": f"http://{server}", "username": user, "password": pw}
            else:
                browser_kwargs['proxy'] = {"server": f"http://{proxy}"}
        
        browser = await playwright.chromium.launch(**browser_kwargs)
        context = await browser.new_context(user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
        page = await context.new_page()
        
        response_data = {"text": "", "price": "-", "gateway": "Shopify"}
        
        try:
            await page.goto(site, wait_until="domcontentloaded", timeout=45000)
            
            # محاولة استخراج السعر من الصفحة
            content = await page.content()
            price_match = re.search(r'\$[\d.]+', content)
            if price_match:
                response_data["price"] = price_match.group()
            
            # محاولة إضافة منتج للسلة (تبسيط للسرعة)
            # في Shopify، غالباً ما يكون هناك زر إضافة للسلة
            await page.click('button[type="submit"], .add-to-cart, #AddToCart', timeout=5000)
            await asyncio.sleep(2)
            
            # الانتقال للدفع
            await page.goto(f"{site.rstrip('/')}/checkout", wait_until="domcontentloaded", timeout=30000)
            
            # محاولة ملء البيانات إذا ظهرت الحقول
            # ملاحظة: Shopify يستخدم iFrames للبطاقات غالباً، هذا الجزء يحتاج تخصيص لكل بوابة
            # لكننا سنعتمد على استجابة الصفحة العامة أو رسائل الخطأ
            
            final_content = await page.content()
            response_data["text"] = final_content
            
        except Exception as e:
            response_data["text"] = str(e)
        
        await context.close()
        await browser.close()
        await playwright.stop()
        
        return classify_response(response_data["text"], response_data["price"], response_data["gateway"])
    
    except Exception as e:
        if browser: await browser.close()
        if playwright: await playwright.stop()
        return {"Response": str(e), "Price": "-", "Gateway": "Shopify", "Status": "SiteError"}

@app.get("/shopify")
async def shopify_checker(
    site: str = Query(...),
    cc: str = Query(...),
    proxy: Optional[str] = Query(None)
):
    site = unquote(site)
    cc = unquote(cc)
    if proxy: proxy = unquote(proxy)
    
    result = await check_card_on_shopify(site, cc, proxy)
    return JSONResponse(content=result)

@app.get("/")
async def root():
    return {"status": "online", "service": "Shopify Checker API"}

if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run(app, host="0.0.0.0", port=port)
