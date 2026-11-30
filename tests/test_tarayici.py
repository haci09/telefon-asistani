"""Artımlı (gece) güncellemenin uçtan uca testi: yerel bir web sunucusuyla."""
import asyncio
import functools
import os
import sys
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dizin import Dizin
from tarayici import Tarayici


class SessizIsleyici(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


def sayfa(yol: Path, baslik: str, govde: str, linkler=()):
    a = "".join(f'<a href="{l}">{l}</a>' for l in linkler)
    yol.write_text(f"<html><head><title>{baslik}</title></head><body><main><h1>{baslik}</h1>"
                   f"<p>{govde}</p>{a}</main></body></html>", encoding="utf-8")


def test_tam_sonra_artimli_guncelleme(tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    sayfa(site / "index.html", "Ana Sayfa", "Universite duyurular ve haberler burada.",
          ["/takvim.html", "/eski.html"])
    sayfa(site / "takvim.html", "Akademik Takvim", "Bahar ders kayitlari 10-12 Subat 2027 tarihleri arasindadir.")
    sayfa(site / "eski.html", "Eski Duyuru", "Bu duyuru kaldirilacak olan eski bir duyurudur, artik gecersiz.")

    sunucu = ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(SessizIsleyici, directory=str(site)))
    threading.Thread(target=sunucu.serve_forever, daemon=True).start()
    kok = f"http://localhost:{sunucu.server_address[1]}"
    d = Dizin(tmp_path / "d.db")
    try:
        # 1) tam tarama
        t = Tarayici("localhost", [kok + "/index.html"], 10**9, guncelleme=False, bekleme=0)
        asyncio.run(t.calistir(d))
        assert d.istatistik()["sayfa"] == 3 and t.sayac["yeni"] == 3

        # 2) hiçbir şey değişmeden güncelleme: hiçbir sayfa yeniden işlenmemeli
        t = Tarayici("localhost", [kok + "/index.html"], 3000, guncelleme=True, bekleme=0)
        asyncio.run(t.calistir(d))
        assert t.sayac["degismedi"] == 3 and t.sayac["yeni"] == t.sayac["degisti"] == 0

        # 3) yeni duyuru eklendi (ana sayfadan bağlantı), takvim değişti, eski duyuru kaldırıldı
        time.sleep(1.1)  # Last-Modified saniye çözünürlüklü
        sayfa(site / "yeni.html", "Yeni Duyuru", "Staj basvurulari 1 Mart 2027 tarihinde baslayacaktir.")
        sayfa(site / "index.html", "Ana Sayfa", "Universite duyurular ve haberler burada.",
              ["/takvim.html", "/yeni.html"])
        sayfa(site / "takvim.html", "Akademik Takvim", "Bahar ders kayitlari 15-19 Subat 2027 tarihleri arasindadir.")
        (site / "eski.html").unlink()
        t = Tarayici("localhost", [kok + "/index.html"], 3000, guncelleme=True, bekleme=0)
        asyncio.run(t.calistir(d))
        assert t.sayac["yeni"] == 1, t.sayac          # yeni.html
        assert t.sayac["degisti"] == 2, t.sayac       # index + takvim
        assert t.sayac["silindi"] == 1, t.sayac       # eski.html
        assert "15-19 Subat" in d.ara("bahar ders kayit")[0]["metin"]
        assert d.ara("staj basvuru")[0]["url"].endswith("/yeni.html")
        assert d.ara("kaldirilacak eski duyuru") == [] or not d.ara("kaldirilacak eski duyuru")[0]["url"].endswith("eski.html")
        assert d.istatistik()["sayfa"] == 3
    finally:
        d.close()
        sunucu.shutdown()
