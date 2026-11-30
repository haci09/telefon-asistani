"""Web sayfası: tarayıcıdan mikrofonla ya da yazarak asistanla konuşma.

    .venv/bin/python web.py            # 127.0.0.1:8504 (Apache /asistan/ buraya yönlendirir)

Tarayıcı 16 kHz PCM16 sesi WebSocket ile ikili olarak gönderir; sunucu asistanın 24 kHz PCM16
sesini ikili, dökümü ve durum bilgisini JSON metin mesajı olarak geri yollar.
"""
import asyncio
import base64
import hmac
import json
import os
import time
from collections import defaultdict, deque
from pathlib import Path

from aiohttp import WSMsgType, web
from dotenv import load_dotenv

KOK = Path(__file__).resolve().parent
os.chdir(KOK)  # veri/ ve sss.yaml göreli yollarla açılıyor
load_dotenv(KOK / ".env", override=True)

from asistan import Asistan  # noqa: E402  (.env yüklendikten sonra)
from ogrenme import DURUMLAR, Ogrenme  # noqa: E402

PORT = int(os.getenv("WEB_PORT", "8504"))
# 0 = sınırsız
AZAMI_ESZAMANLI = int(os.getenv("WEB_AZAMI_ESZAMANLI", "0"))
SAATLIK_IP_SINIRI = int(os.getenv("WEB_SAATLIK_IP_SINIRI", "0"))
WEB_KULLANICI = os.getenv("WEB_KULLANICI", "")
WEB_SIFRE = os.getenv("WEB_SIFRE", "")
ACILIS = ("(Web sayfasından bir ziyaretçi bağlandı; sesle ya da yazarak konuşabilir. "
          "Ziyaretçiyi kuralda yazdığı gibi karşıla.)")

aktif = 0
ip_gecmisi: dict[str, deque] = defaultdict(deque)


def istemci_ip(req: web.Request) -> str:
    xff = req.headers.get("X-Forwarded-For", "")
    return xff.split(",")[0].strip() if xff else (req.remote or "?")


class WebAsistan(Asistan):
    """Dökümü ayrıca tarayıcıya da iletir."""

    def __init__(self, ws: web.WebSocketResponse, loop: asyncio.AbstractEventLoop):
        super().__init__(arayan_no="web")
        self._ws, self._loop = ws, loop
        self.kayit_idleri: set[int] = set()   # bu görüşmede oylanabilecek kayıtlar

    def _tur_kaydedildi(self, kayit_id: int):
        self.kayit_idleri.add(kayit_id)
        self._yolla({"tip": "kayit", "id": kayit_id})

    def _yolla(self, veri: dict):
        if not self._ws.closed:
            asyncio.run_coroutine_threadsafe(self._ws.send_str(json.dumps(veri, ensure_ascii=False)), self._loop)

    def _log(self, kim: str, metin: str):
        super()._log(kim, metin)
        if not metin:
            return
        if kim == "ARAYAN":
            self._yolla({"tip": "dokum", "kim": "siz", "metin": metin})
        elif kim == "ASİSTAN":
            self._yolla({"tip": "dokum", "kim": "asistan", "metin": metin})
        elif kim == "ARAÇ" and metin.startswith("site_ara"):
            self._yolla({"tip": "durum", "metin": "Üniversite sitelerinde arama yapılıyor..."})
        elif kim == "ARAÇ" and metin.startswith(("not_birak", "bilgi_gonder")):
            self._yolla({"tip": "durum", "metin": "E-posta gönderiliyor..."})


@web.middleware
async def giris_kontrolu(req: web.Request, handler):
    """Asistan sayfası herkese açık. Öğrenme paneli ve API'si (kişisel veri ve onay yetkisi içerir)
    WEB_KULLANICI ve WEB_SIFRE ile korunur."""
    korumali = req.path == "/panel" or req.path.startswith("/api/")
    if korumali and WEB_KULLANICI and WEB_SIFRE:
        beklenen = "Basic " + base64.b64encode(f"{WEB_KULLANICI}:{WEB_SIFRE}".encode()).decode()
        if not hmac.compare_digest(req.headers.get("Authorization", "").encode(), beklenen.encode()):
            return web.Response(status=401, text="Giriş gerekli",
                                headers={"WWW-Authenticate": 'Basic realm="Asistan", charset="UTF-8"'})
    return await handler(req)


async def sayfa(req: web.Request):
    return web.FileResponse(KOK / "web" / "index.html")


async def ws_baglanti(req: web.Request):
    global aktif
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
    await ws.prepare(req)

    ip = istemci_ip(req)
    simdi = time.time()
    gecmis = ip_gecmisi[ip]
    while gecmis and simdi - gecmis[0] > 3600:
        gecmis.popleft()
    if SAATLIK_IP_SINIRI and len(gecmis) >= SAATLIK_IP_SINIRI:
        await ws.send_str(json.dumps({"tip": "hata", "metin": "Bir saat içinde çok fazla görüşme başlattınız. "
                                      "Lütfen daha sonra tekrar deneyin."}, ensure_ascii=False))
        await ws.close()
        return ws
    if AZAMI_ESZAMANLI and aktif >= AZAMI_ESZAMANLI:
        await ws.send_str(json.dumps({"tip": "hata", "metin": "Asistan şu anda başka görüşmelerde. "
                                      "Lütfen biraz sonra tekrar deneyin."}, ensure_ascii=False))
        await ws.close()
        return ws
    gecmis.append(simdi)
    aktif += 1

    ses_kuyrugu: asyncio.Queue = asyncio.Queue(maxsize=50)
    metin_kuyrugu: asyncio.Queue = asyncio.Queue(maxsize=20)
    BITIS = object()

    async def ses_girisi():
        while True:
            parca = await ses_kuyrugu.get()
            if parca is BITIS:
                return
            yield parca

    async def metin_girisi():
        while True:
            m = await metin_kuyrugu.get()
            if m is BITIS:
                return
            yield m

    hazir = False

    def ses_cikisi(veri: bytes):
        nonlocal hazir
        if not ws.closed:
            if not hazir:  # Gemini bağlantısı kuruldu, ilk ses geldi
                hazir = True
                asyncio.ensure_future(ws.send_str('{"tip":"hazir"}'))
            asyncio.ensure_future(ws.send_bytes(veri))

    def kesinti():
        if not ws.closed:
            asyncio.ensure_future(ws.send_str('{"tip":"kesinti"}'))

    async def oku():
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                if ses_kuyrugu.full():
                    ses_kuyrugu.get_nowait()  # gecikme birikmesin
                ses_kuyrugu.put_nowait(msg.data)
            elif msg.type == WSMsgType.TEXT:
                try:
                    d = json.loads(msg.data)
                except ValueError:
                    continue
                if d.get("tip") == "metin" and isinstance(d.get("metin"), str) and not metin_kuyrugu.full():
                    metin_kuyrugu.put_nowait(d["metin"])
                elif d.get("tip") == "oy" and asistan and isinstance(d.get("id"), int) \
                        and d["id"] in asistan.kayit_idleri and d.get("oy") in (1, -1, 0):
                    await asyncio.to_thread(asistan.ogrenme.oy_ver, d["id"], d["oy"])
                elif d.get("tip") == "bitir":
                    break

    asistan = None
    okuyucu = asyncio.create_task(oku())
    try:
        await ws.send_str('{"tip":"durum","metin":"Bağlanıyor..."}')
        asistan = WebAsistan(ws, asyncio.get_running_loop())
        okuyucu.add_done_callback(lambda _: asistan.bitti.set())
        await asistan.calistir(ses_girisi=ses_girisi(), ses_cikisi=ses_cikisi, kesinti=kesinti,
                               metin_girisi=metin_girisi(), acilis=ACILIS)
    except Exception as e:  # noqa: BLE001
        print("web görüşme hatası:", repr(e), flush=True)
        if not ws.closed:
            await ws.send_str(json.dumps({"tip": "hata", "metin": "Asistana bağlanılamadı. Lütfen biraz sonra "
                                          "tekrar deneyin."}, ensure_ascii=False))
    finally:
        aktif -= 1
        ses_kuyrugu.put_nowait(BITIS) if not ses_kuyrugu.full() else None
        metin_kuyrugu.put_nowait(BITIS) if not metin_kuyrugu.full() else None
        okuyucu.cancel()
        if not ws.closed:
            await asyncio.sleep(0.3)
            await ws.send_str('{"tip":"bitti"}')
            await ws.close()
    return ws


# ---------------- öğrenme paneli ----------------
_ogrenme: Ogrenme | None = None


def ogrenme() -> Ogrenme:
    global _ogrenme
    if _ogrenme is None:
        _ogrenme = Ogrenme()
    return _ogrenme


async def panel(req: web.Request):
    return web.FileResponse(KOK / "web" / "panel.html")


async def api_ozet(req: web.Request):
    durum = req.query.get("durum") or None
    if durum and durum not in DURUMLAR:
        raise web.HTTPBadRequest(text="geçersiz durum")
    o = ogrenme()
    kayitlar, sayilar, ogrenilen = await asyncio.gather(
        asyncio.to_thread(o.kayitlar, durum), asyncio.to_thread(o.sayilar),
        asyncio.to_thread(o.ogrenilenler))
    return web.json_response({"kayitlar": kayitlar, "sayilar": sayilar, "ogrenilen": ogrenilen},
                             dumps=lambda x: json.dumps(x, ensure_ascii=False))


async def _govde(req: web.Request) -> dict:
    if req.content_type != "application/json":   # başka sitelerden form ile istek atılmasın
        raise web.HTTPUnsupportedMediaType(text="JSON bekleniyor")
    try:
        d = await req.json()
    except ValueError:
        raise web.HTTPBadRequest(text="JSON bekleniyor")
    if not isinstance(d, dict):
        raise web.HTTPBadRequest(text="JSON nesnesi bekleniyor")
    return d


def _metin(d: dict, alan: str) -> str:
    v = d.get(alan, "")
    return v if isinstance(v, str) else ""


async def api_kayit(req: web.Request):
    kid = int(req.match_info["kid"])
    d = await _govde(req)
    o = ogrenme()
    if d.get("islem") == "onayla":
        oid = await asyncio.to_thread(o.onayla, kid, _metin(d, "soru"), _metin(d, "cevap"))
        if not oid:
            raise web.HTTPBadRequest(text="Soru ve cevap boş olamaz.")
        return web.json_response({"durum": "tamam", "ogrenilen_id": oid})
    if d.get("islem") == "reddet":
        if not await asyncio.to_thread(o.reddet, kid):
            raise web.HTTPNotFound()
        return web.json_response({"durum": "tamam"})
    raise web.HTTPBadRequest(text="geçersiz işlem")


async def api_ogrenilen_ekle(req: web.Request):
    d = await _govde(req)
    oid = await asyncio.to_thread(ogrenme().ogrenilen_ekle, _metin(d, "soru"), _metin(d, "cevap"))
    if not oid:
        raise web.HTTPBadRequest(text="Soru ve cevap boş olamaz.")
    return web.json_response({"durum": "tamam", "id": oid})


async def api_ogrenilen(req: web.Request):
    oid = int(req.match_info["oid"])
    d = await _govde(req)
    o = ogrenme()
    if d.get("islem") == "guncelle":
        ok = await asyncio.to_thread(o.ogrenilen_guncelle, oid, _metin(d, "soru"), _metin(d, "cevap"))
    elif d.get("islem") == "kaldir":
        ok = await asyncio.to_thread(o.ogrenilen_kaldir, oid)
    else:
        raise web.HTTPBadRequest(text="geçersiz işlem")
    if not ok:
        raise web.HTTPBadRequest(text="Kayıt bulunamadı ya da alanlar boş.")
    return web.json_response({"durum": "tamam"})


async def saglik(req: web.Request):
    return web.json_response({"durum": "tamam", "aktif_gorusme": aktif})


def uygulama() -> web.Application:
    app = web.Application(middlewares=[giris_kontrolu])
    app.router.add_get("/", sayfa)
    app.router.add_get("/ws", ws_baglanti)
    app.router.add_get("/saglik", saglik)
    app.router.add_get("/panel", panel)
    app.router.add_get("/api/ozet", api_ozet)
    app.router.add_post(r"/api/kayit/{kid:\d+}", api_kayit)
    app.router.add_post("/api/ogrenilen", api_ogrenilen_ekle)
    app.router.add_post(r"/api/ogrenilen/{oid:\d+}", api_ogrenilen)
    app.router.add_static("/static/", KOK / "web", show_index=False)
    return app


if __name__ == "__main__":
    web.run_app(uygulama(), host="127.0.0.1", port=PORT, access_log=None)
