"""Tekrar eden parçalar, aynı metne tek vektör, öncelik ve vektör önbelleği."""
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import arama
from dizin import Dizin

# Gerçek sitelerdeki gibi her sayfanın başında aynı uzun menü / duyuru bloğu (tek başına bir parça olacak kadar uzun)
MENU = " ".join(["Ana Sayfa Hakkimizda Akademik Personel Duyurular Iletisim Ogrenci Isleri Kutuphane Yemekhane menusu baglantilari"] * 9)


def dizin_kur(yol):
    d = Dizin(yol)
    d.ekle("https://www.universite.edu.tr/haber/1", "Haber", MENU + "\n\nKampuste bahar senligi 5 Mayis 2027 tarihinde yapilacak etkinlik duyurusu.")
    d.ekle("https://www.universite.edu.tr/haber/2", "Haber 2", MENU + "\n\nKutuphane final haftasinda yirmi dort saat acik olacaktir sinav donemi icin.")
    d.ekle("https://bilmuh.universite.edu.tr/staj", "Staj", MENU + "\n\nBilgisayar Muhendisligi staj basvurusu icin staj kabul formu doldurulmalidir.")
    d.close()


def test_temizle_tekrarlari_aramadan_cikarir(tmp_path):
    yol = tmp_path / "d.db"
    dizin_kur(yol)
    d = Dizin(yol)
    once = d.istatistik()
    r = d.temizle()
    assert r["sablon"] == 2 and r["kalan"] == once["parca"] - 2
    # birebir aynı menü parçası aramada yalnız bir kez çıkar
    sonuc = d.ara("yemekhane menusu kutuphane baglantilari", limit=20)
    metinler = [x["metin"] for x in sonuc]
    assert len(metinler) == len(set(metinler))
    assert d.istatistik()["sablon"] == 2
    d.close()


def test_eski_dizin_goc_eder(tmp_path):
    """ozet/sablon sütunu olmayan eski dizin açılınca otomatik güncellenmeli."""
    yol = tmp_path / "eski.db"
    db = sqlite3.connect(yol)
    db.executescript("""CREATE TABLE sayfa (id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL, baslik TEXT, tur TEXT, alinma TEXT);
        CREATE TABLE parca (id INTEGER PRIMARY KEY, sayfa_id INTEGER NOT NULL, metin TEXT NOT NULL);
        INSERT INTO sayfa(id,url,baslik,tur) VALUES (1,'u1','b','html'),(2,'u2','b','html');
        INSERT INTO parca(sayfa_id, metin) VALUES (1,'ayni metin ayni metin ayni metin ayni metin'),(2,'ayni metin ayni metin ayni metin ayni metin');""")
    db.commit(); db.close()
    d = Dizin(yol)
    oz = [r[0] for r in d.db.execute("SELECT ozet FROM parca")]
    assert oz[0] and oz[0] == oz[1]
    assert d.temizle()["sablon"] == 1
    d.close()


class SahteEmbed:
    def __init__(self):
        self.cagrilar = []

    def embed_content(self, model, contents, config):
        self.cagrilar.append(list(contents))
        return NS(embeddings=[NS(values=list(np.random.rand(8).astype(float))) for _ in contents])


def test_ayni_metne_tek_istek_ve_oncelik(tmp_path, monkeypatch):
    monkeypatch.setattr(arama, "EMBED_BOYUT", 8)
    monkeypatch.setenv("ONCELIKLI_ADRESLER", "bilmuh.universite.edu.tr")
    yol = tmp_path / "d.db"
    dizin_kur(yol)                               # temizle çalıştırılmadı: menü 3 kez, 3 parça aynı metin
    s = SahteEmbed()
    n = arama.vektorleri_olustur(yol, parti=2, bekleme=0, istemci=NS(models=s), yazdir=lambda *a: None)
    db = sqlite3.connect(yol)
    parca = db.execute("SELECT COUNT(*) FROM parca").fetchone()[0]
    farkli = db.execute("SELECT COUNT(DISTINCT ozet) FROM parca").fetchone()[0]
    vektor = db.execute("SELECT COUNT(*) FROM vektor").fetchone()[0]
    assert n == farkli < parca and vektor == parca         # her farklı metne 1 istek, tüm parçalara vektör
    gonderilen = [m for c in s.cagrilar for m in c]
    assert len(gonderilen) == farkli
    # öncelikli adresin metni ilk partide olmalı
    assert any("staj basvurusu" in m for m in s.cagrilar[0])
    # ikinci çalıştırmada hiçbir şey gönderilmez
    s2 = SahteEmbed()
    assert arama.vektorleri_olustur(yol, istemci=NS(models=s2), yazdir=lambda *a: None) == 0 and not s2.cagrilar
    db.close()


def test_sablonlar_vektor_almaz_ve_onbellek_surume_bagli(tmp_path, monkeypatch):
    monkeypatch.setattr(arama, "EMBED_BOYUT", 8)
    yol = tmp_path / "d.db"
    dizin_kur(yol)
    d = Dizin(yol); d.temizle(); d.close()
    arama.vektorleri_olustur(yol, bekleme=0, istemci=NS(models=SahteEmbed()), yazdir=lambda *a: None)
    db = sqlite3.connect(yol)
    assert db.execute("SELECT COUNT(*) FROM vektor v JOIN parca p ON p.id=v.parca_id WHERE p.sablon=1").fetchone()[0] == 0
    a = arama.Arastirmaci(yol, istemci=NS())
    ids1, mat1 = a._vektorler(db)
    ids2, mat2 = a._vektorler(db)
    assert mat1 is mat2                                    # aynı sürüm: yeniden yüklenmedi
    db.execute("INSERT INTO sayfa(url) VALUES ('x')")      # dizine yazmak tek başına yüklemeyi tetiklemez
    db.commit()
    assert a._vektorler(db)[1] is mat1
    d = Dizin(yol); d.meta_artir("vektor_surum"); d.close()
    assert a._vektorler(db)[1] is not mat1                 # sürüm değişti: yeniden yüklendi
    db.close()
