"""Gemini'ye bağlanmadan asistan döngüsünü sahte bir oturumla dener."""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("GEMINI_API_KEY", "test")

import asistan as A
from dizin import Dizin


class SahteOturum:
    def __init__(self):
        self.gonderilen_ses = 0
        self.tool_yanitlari = []
        self.metinler = []
        self._kuyruk = asyncio.Queue()

    async def send_realtime_input(self, audio=None, text=None, **_):
        if audio is not None:
            self.gonderilen_ses += 1
        if text:
            self.metinler.append(text)
            fc1 = NS(id="1", name="site_ara", args={"sorgu": "ders kayıt haftası"})
            await self._kuyruk.put(NS(data=None, server_content=None, go_away=None,
                                      tool_call=NS(function_calls=[fc1])))

    async def send_tool_response(self, function_responses):
        self.tool_yanitlari.extend(function_responses)
        if len(self.tool_yanitlari) == 1:
            sc = NS(interrupted=False, turn_complete=True,
                    input_transcription=NS(text="kayıt ne zaman"),
                    output_transcription=NS(text="15-19 Eylül."))
            await self._kuyruk.put(NS(data=b"\x01\x02", server_content=sc, go_away=None, tool_call=None))
            fc = NS(id="2", name="not_birak",
                    args={"ad_soyad": "Ali Veli", "eposta": "ali@example.com", "soru": "staj"})
            await self._kuyruk.put(NS(data=None, server_content=None, go_away=None,
                                      tool_call=NS(function_calls=[fc])))
        elif len(self.tool_yanitlari) == 2:
            fc = NS(id="3", name="gorusmeyi_bitir", args={})
            await self._kuyruk.put(NS(data=None, server_content=None, go_away=None,
                                      tool_call=NS(function_calls=[fc])))

    async def receive(self):
        msg = await self._kuyruk.get()
        yield msg


class SahteBaglanti:
    def __init__(self, oturum):
        self.oturum = oturum

    async def __aenter__(self):
        return self.oturum

    async def __aexit__(self, *a):
        return False


def test_dongu(tmp_path, monkeypatch):
    db = tmp_path / "d.db"
    d = Dizin(db)
    d.ekle("https://oidb.universite.edu.tr/takvim.pdf", "takvim",
           "Güz yarıyılı ders kayıt haftası 15-19 Eylül 2026 tarihleri arasındadır. " * 2, tur="pdf")
    d.close()
    monkeypatch.setenv("DIZIN_DOSYASI", str(db))
    monkeypatch.setenv("NOT_CSV", str(tmp_path / "notlar.csv"))
    monkeypatch.setenv("KONUSMA_KAYIT_DIZINI", str(tmp_path / "k"))
    monkeypatch.delenv("SMTP_SUNUCU", raising=False)

    oturum = SahteOturum()
    a = A.Asistan(arayan_no="5551234")
    a.client = NS(aio=NS(live=NS(connect=lambda model, config: SahteBaglanti(oturum))))
    a.arastirmaci._istemci = a.client  # Gemini'ye gitmesin: anlam araması ve okuyucu devre dışı -> ham sonuç
    # config gerçekten kurulabiliyor mu?
    cfg = a._config()
    assert "site_ara" in str(cfg.tools)

    cikan = []

    async def giris():
        for _ in range(5):
            yield b"\x00" * 3200
            await asyncio.sleep(0.01)
        await asyncio.sleep(10)

    loop_call_later = asyncio.BaseEventLoop.call_later

    def hizli(self, delay, cb, *args, **kw):
        # sadece veda beklemesini (4 sn) kısalt; diğer zamanlayıcılara dokunma
        return loop_call_later(self, 0.01 if delay == 4.0 else delay, cb, *args, **kw)

    monkeypatch.setattr(asyncio.BaseEventLoop, "call_later", hizli)
    asyncio.run(asyncio.wait_for(a.calistir(giris(), cikan.append, azami_sure=5), 6))

    assert oturum.metinler, "selam tetiklenmedi"
    assert oturum.gonderilen_ses >= 1
    r1 = oturum.tool_yanitlari[0].response
    assert "15-19 Eylül" in r1["parcalar"][0]["metin"]
    assert oturum.tool_yanitlari[1].response["durum"] == "tamam"
    assert (tmp_path / "notlar.csv").read_text(encoding="utf-8-sig").count("Ali Veli") == 1
    assert cikan == [b"\x01\x02"]
    kayit = next((tmp_path / "k").glob("*.txt")).read_text(encoding="utf-8")
    assert "ARAYAN: kayıt ne zaman" in kayit and "görüşme bitti" in kayit


class KonusanAmaAramayanOturum(SahteOturum):
    """Model 'bakıyorum' der ama aracı çağırmaz; sonra 'notunuzu aldım, ilettim' der ama not_birak'ı çağırmaz."""

    async def send_tool_response(self, function_responses):
        self.tool_yanitlari.extend(function_responses)

    async def send_realtime_input(self, audio=None, text=None, **_):
        if audio is not None:
            self.gonderilen_ses += 1
            return
        self.metinler.append(text)
        n = len(self.metinler)
        def tur(soz):
            return NS(data=None, go_away=None, tool_call=None,
                      server_content=NS(interrupted=False, turn_complete=True,
                                        input_transcription=None,
                                        output_transcription=NS(text=soz)))
        if n == 1:
            await self._kuyruk.put(tur("Bir saniye, bakıyorum."))
        elif n == 2:  # arama uyarısı geldi
            await self._kuyruk.put(tur("Tamam, sorunuzu Bölüm Sekreterliğine ilettim."))
        elif n == 3:  # not uyarısı geldi; model yine çağırmaz, görüşme biter
            await self._kuyruk.put(NS(data=None, server_content=None, go_away=None,
                                      tool_call=NS(function_calls=[NS(id="9", name="gorusmeyi_bitir", args={})])))


def test_uyarilar_ve_dokum_guvencesi(tmp_path, monkeypatch):
    monkeypatch.setenv("DIZIN_DOSYASI", str(tmp_path / "yok.db"))
    monkeypatch.setenv("NOT_CSV", str(tmp_path / "notlar.csv"))
    monkeypatch.setenv("KONUSMA_KAYIT_DIZINI", str(tmp_path / "k"))
    monkeypatch.delenv("SMTP_SUNUCU", raising=False)
    oturum = KonusanAmaAramayanOturum()
    a = A.Asistan()
    a.client = NS(aio=NS(live=NS(connect=lambda model, config: SahteBaglanti(oturum))))
    loop_call_later = asyncio.BaseEventLoop.call_later
    monkeypatch.setattr(asyncio.BaseEventLoop, "call_later",
                        lambda self, d, cb, *ar, **kw: loop_call_later(self, 0.01 if d == 4.0 else d, cb, *ar, **kw))

    async def giris():
        await asyncio.sleep(10)
        yield b""

    asyncio.run(asyncio.wait_for(a.calistir(giris(), lambda b: None, azami_sure=5), 6))
    assert "site_ara aracını çağırmadın" in oturum.metinler[1]
    assert "not_birak aracını çağırmadın" in oturum.metinler[2]
    csv = (tmp_path / "notlar.csv").read_text(encoding="utf-8-sig")
    assert "yapılmadı" in csv and "ilettim" in csv


def test_bilgi_gonder_sinirlari(tmp_path, monkeypatch):
    db = tmp_path / "d.db"
    d = Dizin(db)
    d.ekle("https://oidb.universite.edu.tr/takvim", "takvim", "Bahar ders kayıtları 10-12 Şubat 2027 tarihlerindedir. " * 2)
    d.close()
    monkeypatch.setenv("DIZIN_DOSYASI", str(db))
    monkeypatch.setenv("NOT_CSV", str(tmp_path / "n.csv"))
    gonderilen = []
    import notlar
    monkeypatch.setattr(notlar, "_eposta_gonder", lambda konu, metin, **kw: gonderilen.append((kw.get("alici"), metin)) or True)
    a = A.Asistan()
    a.kayit_dosyasi = None
    a.arastirmaci._istemci = NS()  # Gemini'ye gitmesin

    async def calis():
        fc = lambda n, ar: NS(id="x", name=n, args=ar)
        bg = {"eposta": "ali@example.com", "konu": "Kayıt", "ozet": "10-12 Şubat 2027"}
        r0 = await a._arac_calistir(fc("bilgi_gonder", bg))       # arama yapılmadan -> red
        await a._arac_calistir(fc("site_ara", {"sorgu": "bahar ders kayıt"}))
        r1 = await a._arac_calistir(fc("bilgi_gonder", bg))
        r2 = await a._arac_calistir(fc("bilgi_gonder", bg))
        r3 = await a._arac_calistir(fc("bilgi_gonder", bg))       # 3. -> sınır
        r4 = await a._arac_calistir(fc("bilgi_gonder", {**bg, "eposta": "ali at gmail"}))
        return r0, r1, r2, r3, r4

    r0, r1, r2, r3, r4 = asyncio.run(calis())
    assert r0["durum"] == "hata" and r1["durum"] == "tamam" and r2["durum"] == "tamam"
    assert r3["durum"] == "hata" and "en fazla" in r3["mesaj"]
    assert len(gonderilen) == 2 and gonderilen[0][0] == "ali@example.com"
    assert "https://oidb.universite.edu.tr/takvim" in gonderilen[0][1]



def test_okuyucu_uydurma_baglanti_ayiklar(tmp_path, monkeypatch):
    """Okuyucu modelin cevabındaki, parçalarda olmayan URL'ler atılmalı."""
    import arama
    db = tmp_path / "d.db"
    d = Dizin(db)
    d.ekle("https://oidb.universite.edu.tr/takvim", "Akademik Takvim",
           "Ders Kayitlari 10-12 Subat 2027 tarihleri arasindadir. " * 2)
    d.close()
    cevap = '{"bulundu": true, "cevap": "12 Şubat 2027", "kaynaklar": ["https://oidb.universite.edu.tr/takvim", "https://uydurma.com/x"]}'
    sahte = NS(models=NS(
        embed_content=lambda **kw: (_ for _ in ()).throw(RuntimeError("ağ yok")),
        generate_content=lambda **kw: NS(text=cevap)))
    r = arama.Arastirmaci(db, istemci=sahte).ara("bahar ders kayıt")
    assert r["bulundu"] and r["kaynaklar"] == ["https://oidb.universite.edu.tr/takvim"]
    assert r["yontem"].startswith("kelime+okuyucu(")


def test_arama_surerken_bekleme_cumleleri(tmp_path, monkeypatch):
    """Arama 2,6 sn sürerken bekleme cümleleri sırayla çalınmalı, sonuç gelince durmalı."""
    import time as _t
    monkeypatch.setenv("BEKLEME_ILK_SN", "0.2")
    monkeypatch.setenv("BEKLEME_ARALIK_SN", "1")
    monkeypatch.setenv("KONUSMA_KAYIT_DIZINI", str(tmp_path / "k"))
    a = A.Asistan()
    a.bekleme_sesleri = [b"\x01" * 10, b"\x02" * 10, b"\x03" * 10]
    calinan = []
    a._ses_cikisi = calinan.append

    def yavas_ara(sorgu):
        _t.sleep(2.6)
        return {"bulundu": True, "cevap": "12 Şubat 2027", "kaynaklar": ["https://www.universite.edu.tr/takvim"]}
    monkeypatch.setattr(a, "_site_ara", yavas_ara)

    async def calis():
        r = await a._arac_calistir(NS(id="1", name="site_ara", args={"sorgu": "kayıt"}))
        await asyncio.sleep(1.5)       # sonuçtan sonra yeni cümle çalınmamalı
        return r

    r = asyncio.run(calis())
    assert r["cevap"] == "12 Şubat 2027"
    # 0.2 sn: 1. cümle, 1.2 sn: 2. cümle, 2.2 sn: 3. cümle; 2.6'da arama biter
    assert [c[0] for c in calinan] == [1, 2, 3], calinan


def test_arama_ust_siniri(tmp_path, monkeypatch):
    import time as _t
    monkeypatch.setenv("AZAMI_ARAMA_SN", "0.5")
    monkeypatch.setenv("KONUSMA_KAYIT_DIZINI", str(tmp_path / "k"))
    a = A.Asistan()
    a.bekleme_sesleri = None
    monkeypatch.setattr(a, "_site_ara", lambda s: _t.sleep(3) or {})
    async def calis():
        t0 = _t.monotonic()
        r = await a._arac_calistir(NS(id="1", name="site_ara", args={"sorgu": "x"}))
        return r, _t.monotonic() - t0       # arka plandaki iş parçacığı beklenmeden ölçülür
    r, sure = asyncio.run(calis())
    assert r["bulundu"] is False and "Sekreterliğine" in r["cevap"] and sure < 1.5
