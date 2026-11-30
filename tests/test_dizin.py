import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dizin import Dizin
from metin import fts_query, normalize
from tarayici import html_metin, izinli_host, url_temizle

TAKVIM = """
2026-2027 Eğitim-Öğretim Yılı Akademik Takvimi
Güz Yarıyılı
Ders Kayıt Haftası: 15-19 Eylül 2026
Ekle-Bırak: 29 Eylül - 3 Ekim 2026
Derslerin Başlaması: 22 Eylül 2026
Ara Sınavlar: 10-21 Kasım 2026
Bahar Yarıyılı
Ders Kayıt Haftası: 9-13 Şubat 2027
"""

YEMEK = """Yemekhane Menüsü
Pazartesi: mercimek çorbası, tavuk sote, pilav, yoğurt. Yemekhane 11:30-14:00 arası açıktır.
Salı: ezogelin, kuru fasulye, bulgur pilavı, ayran. Öğrenciler kartla ödeme yapabilir."""


def test_normalize():
    assert normalize("DERS KAYIT HAFTASI'nın") == "ders kayit haftasi nin"
    assert normalize("İstanbul ışık") == "istanbul isik"


def test_fts_query():
    q = fts_query("Merhaba, ders kayıt haftasının son günü ne zaman?")
    assert "ders*" in q and "kayit*" in q and "hafta*" in q
    assert "merhaba" not in q


def test_arama(tmp_path):
    d = Dizin(tmp_path / "d.db")
    d.ekle("https://oidb.universite.edu.tr/takvim.pdf", "akademik-takvim.pdf", TAKVIM, tur="pdf")
    d.ekle("https://sks.universite.edu.tr/yemek", "Yemekhane", YEMEK)
    r = d.ara("ders kayıt haftasının son günü ne zaman")
    assert r and r[0]["url"].endswith("takvim.pdf")
    assert "15-19 Eylül" in r[0]["metin"]
    # yeniden ekleme: kopya oluşmamalı
    d.ekle("https://sks.universite.edu.tr/yemek", "Yemekhane", YEMEK)
    assert d.istatistik()["sayfa"] == 2
    r2 = d.ara("yemekhane kaçta açılıyor")
    assert r2[0]["url"].endswith("/yemek")
    assert d.ara("??") == []
    d.close()


def test_html_ve_link():
    html = b"""<html><head><title>Ogrenci Isleri</title></head><body>
    <nav>menu</nav><main><p>Belge talepleri OBS uzerinden yapilir.</p>
    <a href="/duyuru/1">d</a><a href="https://baska.com/x">x</a>
    <a href="mailto:a@b">m</a></main></body></html>"""
    baslik, metin, linkler = html_metin(html, "https://oidb.universite.edu.tr/")
    assert baslik == "Ogrenci Isleri"
    assert "Belge talepleri" in metin and "menu" not in metin
    assert "https://oidb.universite.edu.tr/duyuru/1" in linkler
    assert izinli_host("bilmuh.universite.edu.tr", "universite.edu.tr")
    assert izinli_host("universite.edu.tr", "universite.edu.tr")
    assert not izinli_host("universite.edu.tr.evil.com", "universite.edu.tr")
    assert url_temizle("http://www.universite.edu.tr/a/#x") == "http://www.universite.edu.tr/a"
    from tarayici import url_anahtar
    assert url_anahtar("http://www.universite.edu.tr/a/") == url_anahtar("https://universite.edu.tr/a")


def test_donem_ipucu(tmp_path):
    d = Dizin(tmp_path / "d.db")
    d.ekle("https://x.universite.edu.tr/t", "Akademik Takvim",
           "Kayit Yenilemeler ve Ders Kayitlari, Danisman Onaylari 10-12 Subat 2027 tarihleri arasindadir.")
    d.ekle("https://x.universite.edu.tr/g", "Akademik Takvim",
           "Kayit Yenilemeler ve Ders Kayitlari, Danisman Onaylari 16-18 Eylul 2026 tarihleri arasindadir.")
    assert d.ara("bahar ders kayıt")[0]["url"].endswith("/t")
    assert d.ara("güz ders kayıt")[0]["url"].endswith("/g")
    d.yeniden_dizinle()
    assert d.ara("bahar ders kayıt")[0]["url"].endswith("/t")
    d.close()


def test_ayni_metin_vektorlere_dokunmaz(tmp_path):
    import sqlite3
    d = Dizin(tmp_path / "d.db")
    metin = "Bahar ders kayitlari 10-12 Subat 2027 tarihleri arasindadir. Danisman onayi gerekir."
    d.ekle("https://x.universite.edu.tr/t", "Takvim", metin, ozet="a")
    pid = d.db.execute("SELECT id FROM parca").fetchone()[0]
    d.db.execute("CREATE TABLE IF NOT EXISTS vektor (parca_id INTEGER PRIMARY KEY, v BLOB NOT NULL)")
    d.db.execute("INSERT INTO vektor VALUES (?, x'00')", (pid,))
    assert d.ekle("https://x.universite.edu.tr/t", "Takvim", metin, ozet="b") == 0          # aynı metin
    assert d.db.execute("SELECT id FROM parca").fetchone()[0] == pid
    assert d.db.execute("SELECT COUNT(*) FROM vektor").fetchone()[0] == 1
    assert d.bilgi("https://x.universite.edu.tr/t")["ozet"] == "b"
    assert d.ekle("https://x.universite.edu.tr/t", "Takvim", metin.replace("10-12", "15-19"), ozet="c") == 1
    assert d.db.execute("SELECT COUNT(*) FROM vektor").fetchone()[0] == 0           # eski vektör silindi
    d.close()
