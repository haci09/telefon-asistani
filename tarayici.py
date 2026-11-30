"""universite.edu.tr ve alt alan adlarını (bölümler, öğrenci işleri...) tarayıp dizine yazar.

İki çalışma şekli var:

    python tarayici.py --tam        # BİR KEZ: sitenin tamamını baştan sona tarar (sayfa sınırı yok)
    python tarayici.py              # HER GECE (varsayılan, --guncelle): sadece değişenleri işler

Gece güncellemesi:
  * Bilinen her sayfaya "son baktığımdan beri değişti mi?" diye sorar (ETag / Last-Modified).
    Değişmeyen sayfa indirilmez; sunucu bu başlıkları vermiyorsa içerik özeti karşılaştırılır.
  * Değişen sayfalar yeniden dizine yazılır, içlerindeki YENİ bağlantılar (yeni duyurular vb.) taranır.
  * Artık bulunmayan (404/410) sayfalar dizinden silinir.
  * Gemini anlam vektörü sadece yeni/değişen parçalar için hesaplanır.

Dizin yerinde güncellenir; tarama sürerken asistan aramaya devam edebilir.
"""
import argparse
import asyncio
import hashlib
import io
import os
import re
import time
from collections import deque
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlparse
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv

from dizin import Dizin

load_dotenv(Path(__file__).with_name(".env"), override=True)

UA = "Telefon-Asistani/1.0 (+ofis ici bilgi asistani)"
ATLA_UZANTI = re.compile(
    r"\.(jpe?g|png|gif|svg|webp|ico|bmp|tiff?|mp[34]|avi|mov|wmv|zip|rar|7z|gz|"
    r"exe|msi|iso|css|js|woff2?|ttf|eot|xlsx?|pptx?|docx?|odt|ods)$",
    re.I,
)
# Giriş gerektiren / dizine değmeyen alanlar
ATLA_YOL = re.compile(r"(login|giris|logout|cikis|wp-admin|/feed|\?share=|/print/)", re.I)


def izinli_host(host: str, alan: str) -> bool:
    host = (host or "").lower()
    return host == alan or host.endswith("." + alan)


def url_temizle(url: str) -> str:
    url, _ = urldefrag(url)
    return url.rstrip("/")


def url_anahtar(url: str) -> str:
    """http ve https aynı sayfa sayılsın diye tekrar kontrolünde şemasız anahtar."""
    p = urlparse(url_temizle(url))
    return (p.netloc.lower().removeprefix("www.") + p.path + ("?" + p.query if p.query else ""))


def html_metin(html: bytes, url: str) -> tuple[str, str, list[str]]:
    soup = BeautifulSoup(html, "html.parser")
    baslik = (soup.title.string or "").strip() if soup.title and soup.title.string else ""
    linkler = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:")):
            continue
        linkler.append(urljoin(url, href))
    for t in soup(["script", "style", "noscript", "nav", "footer", "header", "form", "iframe"]):
        t.decompose()
    ana = soup.find("main") or soup.find(id=re.compile("content|icerik", re.I)) or soup.body or soup
    # Site genelindeki başlık (GENEL_BASLIK_ONEKI ile başlayan) genel olduğunda sayfanın kendi başlığını kullan
    h1 = ana.find(["h1", "h2"]) if hasattr(ana, "find") else None
    if h1 and h1.get_text(strip=True) and (not baslik or baslik.lower().startswith(os.getenv("GENEL_BASLIK_ONEKI", "üniversite").lower())):
        baslik = h1.get_text(" ", strip=True)[:150]
    metin = ana.get_text("\n", strip=True)
    if baslik:
        metin = baslik + "\n" + metin
    return baslik, metin, linkler


def pdf_metin(data: bytes) -> str:
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n".join((page.extract_text() or "") for page in reader.pages[:60])
    except Exception:
        return ""


def ozet(veri: bytes) -> str:
    return hashlib.sha1(veri).hexdigest()


class Tarayici:
    def __init__(self, alan: str, baslangic: list[str], max_sayfa: int, guncelleme: bool = False,
                 eszamanli: int = 4, bekleme: float = 0.3, max_pdf_mb: float = 15):
        self.alan = alan
        self.baslangic = [url_temizle(u) for u in baslangic]
        self.kuyruk: deque[tuple[str, bool]] = deque()   # (url, bilinen_sayfa_mi)
        self.gorulen: set[str] = set()
        self.max_sayfa = max_sayfa
        self.guncelleme = guncelleme
        self.eszamanli = eszamanli
        self.bekleme = bekleme
        self.max_pdf = int(max_pdf_mb * 1024 * 1024)
        self.robots: dict[str, RobotFileParser | None] = {}
        self.sayac = {"degismedi": 0, "yeni": 0, "degisti": 0, "silindi": 0, "hata": 0, "atlandi": 0}

    def _kuyruga(self, url: str, bilinen: bool = False):
        a = url_anahtar(url)
        if a not in self.gorulen:
            self.gorulen.add(a)
            self.kuyruk.append((url, bilinen))

    async def robots_izin(self, client: httpx.AsyncClient, url: str) -> bool:
        p = urlparse(url)
        kok = f"{p.scheme}://{p.netloc}"
        if kok not in self.robots:
            rp = RobotFileParser()
            try:
                r = await client.get(kok + "/robots.txt", timeout=10)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                    self.robots[kok] = rp
                else:
                    self.robots[kok] = None
            except Exception:
                self.robots[kok] = None
        rp = self.robots[kok]
        return True if rp is None else rp.can_fetch(UA, url)

    def link_ekle(self, link: str):
        link = url_temizle(link)
        p = urlparse(link)
        if p.scheme not in ("http", "https") or not izinli_host(p.hostname, self.alan):
            return
        if ATLA_UZANTI.search(p.path) or ATLA_YOL.search(link):
            return
        self._kuyruga(link)

    async def isle(self, client: httpx.AsyncClient, dizin: Dizin, url: str, bilinen: bool):
        if not await self.robots_izin(client, url):
            self.sayac["atlandi"] += 1
            return
        eski = dizin.bilgi(url) if bilinen else None
        basliklar = {}
        if eski and self.guncelleme:
            if eski.get("etag"):
                basliklar["If-None-Match"] = eski["etag"]
            if eski.get("son_degisiklik"):
                basliklar["If-Modified-Since"] = eski["son_degisiklik"]
        try:
            r = await client.get(url, timeout=20, headers=basliklar)
        except Exception:
            self.sayac["hata"] += 1
            return
        if r.status_code == 304:                     # sunucu "değişmedi" dedi: indirmeden geç
            dizin.kontrol_edildi(url)
            self.sayac["degismedi"] += 1
            return
        if r.status_code in (404, 410) and eski is not None:
            dizin.sil(url)                           # sayfa kaldırılmış
            self.sayac["silindi"] += 1
            return
        if r.status_code != 200 or not izinli_host(r.url.host, self.alan):
            self.sayac["hata"] += 1
            return
        oz = ozet(r.content)
        if eski and eski.get("ozet") == oz:          # başlık yok ama içerik aynı
            dizin.kontrol_edildi(url)
            self.sayac["degismedi"] += 1
            return
        etag, son = r.headers.get("etag"), r.headers.get("last-modified")
        ctype = r.headers.get("content-type", "").lower()
        if "pdf" in ctype or url.lower().endswith(".pdf"):
            if len(r.content) > self.max_pdf:
                self.sayac["atlandi"] += 1
                return
            metin = pdf_metin(r.content)
            if metin.strip():
                dizin.ekle(url, Path(urlparse(url).path).name, metin, tur="pdf",
                           etag=etag, son_degisiklik=son, ozet=oz)
        elif "html" in ctype:
            baslik, metin, linkler = html_metin(r.content, str(r.url))
            if metin.strip():
                dizin.ekle(url, baslik, metin, tur="html", etag=etag, son_degisiklik=son, ozet=oz)
            for l in linkler:
                self.link_ekle(l)
        else:
            return
        self.sayac["degisti" if eski else "yeni"] += 1
        await asyncio.sleep(self.bekleme)

    async def calistir(self, dizin: Dizin):
        for u in self.baslangic:              # ana sayfalar her seferinde kontrol edilir
            self._kuyruga(u, bilinen=dizin.bilgi(u) is not None)
        if self.guncelleme:
            for u in dizin.tum_urller():      # bilinen tüm sayfalar: sadece "değişti mi?" sorulur
                self._kuyruga(u, bilinen=True)
        bilinen_sayisi = len(self.kuyruk)
        islenen = yeni_indirilen = 0
        t0 = time.time()
        headers = {"User-Agent": UA, "Accept-Language": "tr-TR,tr;q=0.9"}
        async with httpx.AsyncClient(headers=headers, follow_redirects=True, verify=True) as client:
            while self.kuyruk:
                grup = []
                while self.kuyruk and len(grup) < self.eszamanli:
                    url, bilinen = self.kuyruk.popleft()
                    if not bilinen:
                        if yeni_indirilen >= self.max_sayfa:
                            continue          # yeni sayfa sınırı doldu; bilinenleri kontrol etmeye devam
                        yeni_indirilen += 1
                    grup.append((url, bilinen))
                if not grup:
                    continue
                await asyncio.gather(*(self.isle(client, dizin, u, b) for u, b in grup))
                islenen += len(grup)
                if islenen % 100 < self.eszamanli:
                    dizin.db.commit()
                    s = self.sayac
                    print(f"[{time.time()-t0:5.0f}s] {islenen} url | yeni={s['yeni']} değişti={s['degisti']} "
                          f"değişmedi={s['degismedi']} silindi={s['silindi']} hata={s['hata']} "
                          f"kuyruk={len(self.kuyruk)}", flush=True)
        dizin.db.commit()
        return bilinen_sayisi


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    kip = ap.add_mutually_exclusive_group()
    kip.add_argument("--tam", action="store_true", help="Sitenin tamamını baştan sona tara (ilk kurulumda bir kez)")
    kip.add_argument("--guncelle", action="store_true", help="Sadece değişenleri işle (varsayılan)")
    ap.add_argument("--max", type=int, default=None,
                    help="En fazla kaç YENİ sayfa indirilsin (tam taramada varsayılan sınırsız, "
                         "güncellemede 3000)")
    ap.add_argument("--dizin", default=os.getenv("DIZIN_DOSYASI", "veri/dizin.db"))
    args = ap.parse_args()

    guncelleme = not args.tam
    max_yeni = args.max if args.max is not None else (
        int(os.getenv("GUNCELLEME_MAX_YENI_SAYFA", "3000")) if guncelleme else 10**9)
    alan = os.getenv("TARAMA_ALAN", "universite.edu.tr")
    baslangic = [u.strip() for u in os.getenv(
        "TARAMA_BASLANGIC", "https://www.universite.edu.tr").split(",") if u.strip()]

    hedef = Path(args.dizin)
    hedef.parent.mkdir(parents=True, exist_ok=True)
    d = Dizin(hedef)
    once = d.istatistik()
    print(f"{'GÜNCELLEME' if guncelleme else 'TAM TARAMA'} başlıyor | dizinde {once['sayfa']} sayfa")
    t = Tarayici(alan, baslangic, max_yeni, guncelleme=guncelleme)
    asyncio.run(t.calistir(d))

    # SSS dosyasını da dizine ekle (değişmişse yenilenir)
    from sss import sss_yukle
    for i, (soru, cevap) in enumerate(sss_yukle()):
        d.ekle(f"sss://{i}", soru, f"{soru}\n{cevap}", tur="sss")
    d.db.commit()
    tmz = d.temizle()                      # tekrar eden menü/duyuru metinlerini aramadan çıkar
    print(f"Tekrar eden parçalar: {tmz['sablon']} / {tmz['toplam']} aramadan çıkarıldı.")
    ist = d.istatistik()
    d.close()
    s = t.sayac
    print(f"Tarama bitti: yeni={s['yeni']} değişti={s['degisti']} değişmedi={s['degismedi']} "
          f"silindi={s['silindi']} hata={s['hata']} | dizin: {ist['sayfa']} sayfa, {ist['parca']} parça")

    # Anlam dizini (Gemini Embedding): sadece vektörü olmayan, yani yeni/değişen parçalar için
    if os.getenv("GEMINI_API_KEY") and os.getenv("ANLAM_ARAMASI", "evet") == "evet":
        from arama import vektorleri_olustur
        try:
            vektorleri_olustur(hedef)
        except Exception as e:
            print(f"Anlam dizini tamamlanamadı ({e}); kalan parçalar sonraki gece tamamlanır.")


if __name__ == "__main__":
    main()
