import asyncio

from ogrenme import Ogrenme


def test_kayit_onay_ve_talimat(tmp_path):
    o = Ogrenme(str(tmp_path / "o.db"))
    assert o.kaydet("web", "soru", "cevap", []) is None          # arama yoksa kaydedilmez
    a = o.kaydet("web", "Ders kayıt ne zaman?", "8-12 Şubat.", [{"sorgu": "ders kayıt", "bulundu": True,
                                                               "kaynaklar": ["https://x/1", "https://x/1"]}])
    b = o.kaydet("web", "Staj kaç gün?", "Bulamadım.", [{"sorgu": "staj", "bulundu": False}])
    assert o.sayilar()["bekliyor"] == 1 and o.sayilar()["cevapsiz"] == 1
    assert o.kayitlar("bekliyor")[0]["kaynaklar"] == ["https://x/1"]
    assert o.oy_ver(a, 1) and o.kayitlar("bekliyor")[0]["oy"] == 1
    assert not o.oy_ver(a, 5)
    assert o.onayla(b) is None                                     # cevapsız soru cevap yazılmadan onaylanmaz
    assert o.onayla(b, cevap="20 iş günü.")
    assert o.onayla(a, cevap="8-12 Şubat 2027.")
    metin = o.talimat_metni()
    assert "20 iş günü." in metin and "8-12 Şubat 2027." in metin and "Bulamadım" not in metin
    oid = o.ogrenilenler()[0]["id"]
    assert o.ogrenilen_kaldir(oid)
    assert len(o.ogrenilenler()) == 1
    assert o.sayilar()["onaylandi"] == 2


class _FC:
    def __init__(self, name, args):
        self.name, self.args = name, args


def test_asistan_turu_kaydeder(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "x")
    monkeypatch.setenv("OGRENME_DB", str(tmp_path / "o.db"))
    monkeypatch.setenv("KONUSMA_KAYDI", "hayir")
    monkeypatch.setenv("DIZIN_DOSYASI", str(tmp_path / "d.db"))
    import asistan
    a = asistan.Asistan(arayan_no="web")
    a.bekleme_sesleri = []
    a._site_ara = lambda s: {"bulundu": True, "cevap": "c", "kaynaklar": ["https://k"]}
    kayitlar = []
    a._tur_kaydedildi = kayitlar.append
    a._log("ARAYAN", "Ders kayıt ne zaman?")
    a._tur_kaydet("Bakıyorum.")                       # arama yok: kaydedilmez, soru bekletilir
    asyncio.run(a._arac_calistir(_FC("site_ara", {"sorgu": "ders kayıt"})))
    a._tur_kaydet("Ders kayıtları 8-12 Şubat.")
    assert len(kayitlar) == 1
    k = a.ogrenme.kayitlar()[0]
    assert k["soru"] == "Ders kayıt ne zaman?" and k["durum"] == "bekliyor" and k["kaynaklar"] == ["https://k"]
    a.ogrenme.onayla(k["id"])
    assert "Ders kayıtları 8-12 Şubat." in a._config().system_instruction


def test_eslesen(tmp_path):
    o = Ogrenme(str(tmp_path / "o.db"))
    o.ogrenilen_ekle("Bahar dönemi ders kayıtları ne zaman?", "8-12 Şubat 2027.")
    assert o.eslesen("2026-2027 bahar dönemi ders kayıt tarihleri")["cevap"] == "8-12 Şubat 2027."
    assert o.eslesen("güz dönemi ders kayıt tarihleri") is None
    assert o.eslesen("staj süresi", "Bahar dönemi ders kayıtları ne zaman?")
    assert o.eslesen("") is None
