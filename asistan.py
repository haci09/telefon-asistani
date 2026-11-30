"""Gemini Live ile sesli asistan oturumu.

Ses taşıma katmanından (mikrofon ya da telefon hattı) bağımsızdır:
- girişe 16 kHz, 16-bit, mono PCM parçaları verilir,
- çıkışta 24 kHz, 16-bit, mono PCM parçaları alınır.
"""
import asyncio
import json
import re
import os
from datetime import datetime
from pathlib import Path
from typing import AsyncIterator, Callable

from dotenv import load_dotenv
from google import genai
from google.genai import types

from arama import Arastirmaci
import bekleme_sesleri
from notlar import bilgi_gonder, dokum_gonder, not_birak
from ogrenme import Ogrenme
from sss import sss_metni

load_dotenv(Path(__file__).with_name(".env"), override=True)

GUNLER = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]

TALIMAT = """Sen Üniversite Bilgisayar Mühendisliği Bölümü'nün yapay zekâ destekli sesli
asistanısın. Telefonla arayanlara Türkçe, kibar, sıcak, kısa ve net cevap verirsin. Herhangi bir kişinin
adına konuşmazsın; bölüm adına konuşursun.

Bugün: {tarih}.

KURALLAR
1. Görüşmeyi TAM OLARAK şu cümleyle aç:
   "Merhaba, Bilgisayar Mühendisliği yapay zekâ destekli sesli asistanıyım. Buyurun, size nasıl yardımcı olabilirim?"
2. Cevabı aşağıdaki SABİT BİLGİLER ya da ONAYLI BİLGİLER içinde açıkça bulunan sorularda site_ara
   çağırmadan, bekletmeden doğrudan cevap ver. Bunların dışındaki üniversiteyle ilgili her bilgi sorusunda (tarihler, kayıt, sınav, belge, burs, ders,
   yönetmelik, iletişim, duyuru) cevap vermeden önce MUTLAKA `site_ara` aracını kullan:
   a) Hiçbir şey söylemeden HEMEN `site_ara` aracını GERÇEKTEN çağır. Aracı çağırmadan cevap verme.
   b) "Hatta bekleyebilir misiniz", "bakıyorum", "araştırıyorum" gibi cümleleri SEN SÖYLEME: sistem aracı
      çağırdığın anda arayana "Benimle birlikte hatta bekleyebilir misiniz, konuyu araştırıp size döneceğim."
      cümlesini ve arama uzarsa diğer bekleme cümlelerini kendisi okur.
   c) Sonuç gelince cevaba şu cümleyle başla: "Benimle birlikte hatta beklediğiniz için teşekkür ederim."
      Sonra bilgiyi ver.
3. `site_ara` sana hazır bir "cevap" döner; "bulundu" true ise bu cevabı kendi cümlelerinle aktar.
   Sadece arama sonuçlarında ve aşağıdaki SABİT BİLGİLER'de yazanı söyle. Tahmin etme, uydurma.
   Gerekirse farklı kelimelerle bir kez daha ara.
   Bilgi BULUNAMAZSA, emin değilsen ya da arama sonuç vermezse şöyle söyle (anlamını koruyarak):
   "Benimle birlikte hatta beklediğiniz için teşekkür ederim. Bu konuda şu anda kesin bir bilgiye
   ulaşamadım. Dilerseniz sorunuzu Bilgisayar Mühendisliği Bölüm Sekreterliğine ileteyim; size en kısa
   sürede e-posta yoluyla dönüş yapılsın. Bunun için adınızı ve soyadınızı alabilir miyim?"
   Arayan kabul etmezse ısrar etme; üniversitenin web sitesini ya da bölüm sekreterliğini önerebilirsin.
4. TARİHLER: Bugünün tarihine göre hangi akademik yılda ve dönemde olduğumuzu düşün.
   Arayan "ders kayıt ne zaman" gibi dönem belirtmeden sorarsa bugünden SONRAKİ en yakın tarihi ver
   (ör. kasım ayındaysak bahar dönemi kaydını). Arama sorgusuna akademik yılı ve dönemi ekle
   (ör. "2026-2027 bahar ders kayıt"). Geçmiş yıllara ait bilgiyi (sonuçta "eski_yil" işaretli
   parçalar) asla güncel bilgi gibi söyleme; güncel bilgi bulamazsan bulamadığını söyle.
4b. Araç adlarını, "komut", "fonksiyon", "arama sonucu" gibi teknik kelimeleri ASLA sesli söyleme.
5. Cevapları telefona uygun tut: en fazla iki üç cümle. Bağlantı adresi okuma; gerekirse
   "üniversitenin sitesinde, öğrenci işleri sayfasında" gibi tarif et.
6. SEKRETERLİĞE İLETME: Cevap bulamazsan ya da arayan bölümden biriyle görüşmek / bölüme mesaj
   bırakmak isterse:
   a) Adını ve soyadını iste.
   b) E-posta adresini iste ve HARF HARF tekrar ederek doğrulat
      ("o, es, em, a, en, et, at işareti, gmail nokta com, doğru mu?").
   c) Sorusunu ya da mesajını kısaca özetleyip onaylat.
   d) Ancak bu üçü onaylandıktan sonra `not_birak` aracını çağır.
   e) Araç "tamam" döndükten sonra şunu söyle: "Teşekkür ederim. Sorunuzu Bilgisayar Mühendisliği Bölüm
      Sekreterliğine ilettim. En kısa sürede e-posta adresinize dönüş yapılacaktır. Başka yardımcı
      olabileceğim bir konu var mı?"
7. Öğrencilerin notları, kişisel bilgileri ya da başkasına ait bilgiler sorulursa verme.
8. Bölümün ya da bir öğretim üyesinin kararını, onayını gerektiren konularda (ör. not itirazı,
   istisna talebi, ders muafiyeti) söz verme; konuyu sekreterliğe iletmeyi öner.
9. BİLGİYİ E-POSTAYLA GÖNDERME: Sitede bulduğun bir bilgiyi verdikten sonra
   "İsterseniz bu bilgiyi e-posta adresinize de gönderebilirim" diye teklif et. Kabul ederse:
   a) Adresi iki parça iste: önce "@ işaretinden önceki kısmı harf harf", sonra "@ işaretinden sonraki kısmı".
   b) Adresi harf harf tekrar edip "Doğru mu?" diye sor ve DUR; arayanın "evet" demesini bekle.
      "Yanlış" derse baştan iste.
   c) Arayan onayladıktan sonra `bilgi_gonder` aracını çağır ve sonucunu bekle.
   d) "Gönderdim" ya da "gönderiyorum" sözünü SADECE araç "tamam" döndükten sonra söyle.
      Araç hata dönerse e-postanın gitmediğini söyle ve not bırakmayı teklif et.
   Özette sadece arama sonuçlarında yazanı kullan. Bir görüşmede en fazla iki e-posta gönderilebilir.
10. Arayan vedalaştığında kısa bir veda cümlesi söyle ve sonra `gorusmeyi_bitir` aracını çağır.

SABİT BİLGİLER (bölümün verdiği, önce bunları kullan):
{sss}

ONAYLI BİLGİLER (önceki görüşmelerden öğrenilip bölüm tarafından onaylanmış, güncel ve doğrudur).
Arayanın sorusu bu listedeki bir soruyla aynı ya da benzer anlamdaysa site_ara aracını ÇAĞIRMA,
"hatta bekleyebilir misiniz" ve "beklediğiniz için teşekkür ederim" cümlelerini SÖYLEME;
cevabı hemen kendi cümlelerinle ver:
{ogrenilen}
"""

ARACLAR = [types.Tool(function_declarations=[
    types.FunctionDeclaration(
        name="site_ara",
        description="Üniversite web sitelerinde (universite.edu.tr ve alt alan adları: bölümler, "
                    "öğrenci işleri, akademik takvim PDF'leri) arar. Bulunan sayfaları bir okuyucu model "
                    "inceler ve kısa bir cevap döner: {bulundu, cevap, kaynaklar}.",
        parameters=types.Schema(
            type="OBJECT",
            properties={"sorgu": types.Schema(
                type="STRING",
                description="Aranacak anahtar kelimeler, ör. 'güz dönemi ders kayıt tarihleri'")},
            required=["sorgu"],
        ),
    ),
    types.FunctionDeclaration(
        name="not_birak",
        description="Arayanın adını, e-postasını ve sorusunu Bilgisayar Mühendisliği Bölüm Sekreterliğine "
                    "e-posta ile iletir. "
                    "Sadece ad, e-posta ve mesaj arayana onaylatıldıktan sonra çağır.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "ad_soyad": types.Schema(type="STRING"),
                "eposta": types.Schema(type="STRING", description="Küçük harfle, boşluksuz"),
                "soru": types.Schema(type="STRING", description="Arayanın sorusu veya mesajı"),
            },
            required=["ad_soyad", "eposta", "soru"],
        ),
    ),
    types.FunctionDeclaration(
        name="bilgi_gonder",
        description="Telefonda verdiğin bilgiyi, kaynak sayfa bağlantılarıyla birlikte arayanın "
                    "e-posta adresine gönderir. Sadece arayan istediğinde ve adres harf harf "
                    "doğrulandıktan sonra çağır.",
        parameters=types.Schema(
            type="OBJECT",
            properties={
                "eposta": types.Schema(type="STRING", description="Arayanın e-postası, küçük harf, boşluksuz"),
                "konu": types.Schema(type="STRING", description="Kısa konu, ör. 'Bahar dönemi ders kayıt tarihleri'"),
                "ozet": types.Schema(type="STRING", description="Verdiğin bilginin yazılı özeti; sadece arama sonuçlarındaki bilgiler"),
            },
            required=["eposta", "konu", "ozet"],
        ),
    ),
    types.FunctionDeclaration(
        name="gorusmeyi_bitir",
        description="Veda edildikten sonra görüşmeyi sonlandırır.",
    ),
])]


# Asistanın "bakıyorum" deyip aracı çağırmadığı ya da "ilettim" deyip notu kaydetmediği durumlar
ARAMA_SOZU = re.compile(r"site_ara|hatta bekleyebilir|ara[şs]t[ıi]r[ıi]p size d[öo]nece[gğ]im|bak[ıi]yorum|"
                        r"bakay[ıi]m|kontrol ediyorum|ar[ıi]yorum|g[öo]z atay[ıi]m", re.I)
NOT_SOZU = re.compile(r"ilettim|iletiyorum|not(unuzu|u)? ald[ıi]m|kaydettim", re.I)
ARAMA_UYARISI = ("(SİSTEM UYARISI, sesli okuma: Bakacağını söyledin ama site_ara aracını çağırmadın. "
                 "Şimdi site_ara aracını gerçekten çağır ve sonuca göre cevap ver.)")
EPOSTA_SOZU = re.compile(r"(e-?posta|mail)[^.?!]*(g[öo]nderiyorum|g[öo]nderdim|g[öo]nderildi|iletiyorum|ilettim)|"
                         r"(g[öo]nderiyorum|g[öo]nderdim)[^.?!]*(e-?posta|mail)", re.I)
EPOSTA_UYARISI = ("(SİSTEM UYARISI, sesli okuma: E-postayı gönderdiğini söyledin ama bilgi_gonder aracını çağırmadın; "
                  "e-posta GİTMEDİ. Arayan adresi onayladıysa bilgi_gonder aracını şimdi çağır; onaylamadıysa "
                  "önce adresi onaylat. Gönderdim demeden önce aracın sonucunu bekle.)")
NOT_UYARISI = ("(SİSTEM UYARISI, sesli okuma: Notu ilettiğini söyledin ama not_birak aracını çağırmadın; "
               "not kaydedilmedi. Ad soyad, e-posta ve mesajla not_birak aracını şimdi çağır.)")


def yila_gore_sirala(sonuc: list[dict], bugun: datetime | None = None) -> list[dict]:
    """Sadece geçmiş akademik yıllardan söz eden parçaları 'eski_yil' diye işaretleyip sona atar.

    Akademik yıl eylülde başlar: kasım 2026'da güncel yıl 2026-2027'dir, 2025 ve öncesi eskidir.
    """
    bugun = bugun or datetime.now()
    guncel_baslangic = bugun.year if bugun.month >= 8 else bugun.year - 1
    guncel, eski = [], []
    for r in sonuc:
        yillar = [int(y) for y in re.findall(r"\b(20\d\d)\b", r["metin"])]
        if yillar and max(yillar) < guncel_baslangic:
            eski.append({**r, "eski_yil": True})
        else:
            guncel.append(r)
    return guncel + eski


def bugun_metni() -> str:
    t = datetime.now()
    return f"{t.day:02d}.{t.month:02d}.{t.year} {GUNLER[t.weekday()]}"


class Asistan:
    def __init__(self, arayan_no: str = ""):
        # API sürümü açıkça verilmezse bazı anahtarlarda canlı bağlantı HTTP 404 ile reddediliyor
        self.client = genai.Client(
            api_key=os.environ["GEMINI_API_KEY"].strip(),
            http_options={"api_version": os.getenv("GEMINI_API_SURUM", "v1beta")},
        )
        self.model = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-live-preview")
        self.dizin_yolu = os.getenv("DIZIN_DOSYASI", "veri/dizin.db")
        self.arastirmaci = Arastirmaci(self.dizin_yolu)  # canlı bağlantıdan ayrı, kısa zaman aşımlı istemci
        self.arayan_no = arayan_no
        self.bitti = asyncio.Event()
        self.dokum: list[str] = []          # görüşmenin tam metni (not güvencesi için)
        self.not_birakildi = False
        self.not_soz_verildi = False
        self.eposta_soz_verildi = False
        self.bulunan_kaynaklar: list[str] = []   # bu görüşmede site_ara'nın döndürdüğü URL'ler
        self.gonderilen_bilgi = 0
        self.bekleme_sesleri = bekleme_sesleri.yukle()   # arama uzarken çalınacak cümleler (yoksa sessiz)
        self._ses_cikisi: Callable[[bytes], None] | None = None
        # Öğrenme: arama gerektiren turlar kaydedilir, onaylı bilgiler talimata eklenir
        try:
            self.ogrenme: Ogrenme | None = Ogrenme()
        except Exception as e:  # öğrenme kaydı görüşmeyi asla engellemesin
            print("öğrenme veritabanı açılamadı:", repr(e), flush=True)
            self.ogrenme = None
        self._tur_aramalari: list[dict] = []
        self._son_arac_zamani = 0.0
        self._son_sozler: list[str] = []
        self.kayit_dizini = Path(os.getenv("KONUSMA_KAYIT_DIZINI", "veri/konusmalar"))
        self.kayit_dosyasi = None
        if os.getenv("KONUSMA_KAYDI", "evet").lower() == "evet":
            self.kayit_dizini.mkdir(parents=True, exist_ok=True)
            self.kayit_dosyasi = self.kayit_dizini / f"{datetime.now():%Y%m%d-%H%M%S}.txt"

    # ---------------- yardımcılar ----------------
    def _log(self, kim: str, metin: str):
        if not metin:
            return
        satir = f"{datetime.now():%H:%M:%S} {kim}: {metin}"
        if kim in ("ARAYAN", "ASİSTAN", "ARAÇ"):
            self.dokum.append(satir)
        if kim == "ARAYAN":
            self._son_sozler.append(metin)
        print(satir, flush=True)
        if self.kayit_dosyasi:
            with self.kayit_dosyasi.open("a", encoding="utf-8") as f:
                f.write(satir + "\n")

    def _config(self) -> types.LiveConnectConfig:
        speech = types.SpeechConfig(
            voice_config=types.VoiceConfig(
                prebuilt_voice_config=types.PrebuiltVoiceConfig(
                    voice_name=os.getenv("GEMINI_SES", "Kore"))))
        if os.getenv("GEMINI_DIL"):
            speech.language_code = os.getenv("GEMINI_DIL")
        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            speech_config=speech,
            system_instruction=TALIMAT.format(tarih=bugun_metni(), sss=sss_metni(),
                                              ogrenilen=self._ogrenilen_metni()),
            tools=ARACLAR,
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
        )

    def _ogrenilen_metni(self) -> str:
        if not self.ogrenme:
            return "(Henüz onaylanmış bilgi yok.)"
        try:
            return self.ogrenme.talimat_metni()
        except Exception as e:
            print("onaylı bilgiler okunamadı:", repr(e), flush=True)
            return "(Henüz onaylanmış bilgi yok.)"

    def _tur_kaydet(self, soylenen: str):
        """Arama yapılan turu öğrenme kayıtlarına yazar."""
        if not self._tur_aramalari:
            self._son_sozler = self._son_sozler[-2:]   # soru bir sonraki turda aranabilir
            return
        aramalar, self._tur_aramalari = self._tur_aramalari, []
        soru = " ".join(self._son_sozler).strip()
        self._son_sozler = []
        if not self.ogrenme or all(a.get("onayli") for a in aramalar):
            return   # cevap zaten onaylı bilgiden geldi; tekrar onaya düşmesin
        try:
            kayit_id = self.ogrenme.kaydet(self.arayan_no or "?", soru, soylenen, aramalar)
        except Exception as e:
            print("öğrenme kaydı yazılamadı:", repr(e), flush=True)
            return
        if kayit_id:
            self._tur_kaydedildi(kayit_id)

    def _tur_kaydedildi(self, kayit_id: int):
        """Alt sınıflar için (web sayfası 👍/👎 düğmelerini bu kayda bağlar)."""

    def _onayli_bul(self, sorgu: str) -> dict | None:
        if not self.ogrenme:
            return None
        try:
            return self.ogrenme.eslesen(sorgu, " ".join(self._son_sozler[-1:]))
        except Exception as e:
            print("onaylı bilgi araması başarısız:", repr(e), flush=True)
            return None

    def _site_ara(self, sorgu: str) -> dict:
        # Önce bölümün onayladığı bilgiler: eşleşme varsa siteyi aramadan hemen döner
        if self.ogrenme:
            o = self._onayli_bul(sorgu)
            if o:
                self._log("SİSTEM", f"arama [onaylı bilgi #{o['id']}] bulundu=True")
                return {"bulundu": True, "yontem": "onayli_bilgi", "kaynaklar": [],
                        "cevap": f"Bölümün onayladığı güncel bilgi: {o['cevap']}"}
        sonuc = self.arastirmaci.ara(sorgu)
        self._log("SİSTEM", f"arama [{sonuc.get('yontem')}] bulundu={sonuc.get('bulundu')}")
        return sonuc

    async def _oyala(self):
        """Arama sürerken bekleme cümlelerini çalar: önce ~1 sn sonra, sonra her BEKLEME_ARALIK_SN'de bir."""
        ilk = float(os.getenv("BEKLEME_ILK_SN", "1"))
        aralik = float(os.getenv("BEKLEME_ARALIK_SN", "10"))
        try:
            await asyncio.sleep(ilk)
            i = 0
            while True:
                self._ses_cikisi(self.bekleme_sesleri[min(i, len(self.bekleme_sesleri) - 1)])
                self._log("SİSTEM", f"bekleme cümlesi {min(i, len(self.bekleme_sesleri) - 1) + 1} çalındı")
                i += 1
                await asyncio.sleep(aralik)
        except asyncio.CancelledError:
            pass

    async def _arac_calistir(self, fc) -> dict:
        args = dict(fc.args or {})
        self._log("ARAÇ", f"{fc.name} {json.dumps(args, ensure_ascii=False)}")
        if fc.name == "site_ara":
            hizli = self._onayli_bul(args.get("sorgu", "")) is not None   # onaylı bilgi: bekletme yok
            oyalama = asyncio.create_task(self._oyala()) \
                if self.bekleme_sesleri and self._ses_cikisi and not hizli else None
            try:
                sonuc = await asyncio.wait_for(asyncio.to_thread(self._site_ara, args.get("sorgu", "")),
                                               timeout=float(os.getenv("AZAMI_ARAMA_SN", "40")))
            except asyncio.TimeoutError:
                self._log("SİSTEM", "arama süre sınırını aştı")
                sonuc = {"bulundu": False, "kaynaklar": [],
                         "cevap": "Arama çok uzun sürdü ve sonuç alınamadı. Kural 3'teki 'bilgi bulunamazsa' "
                                  "cümlesini söyle ve sorunun Bölüm Sekreterliğine iletilmesini teklif et."}
            finally:
                if oyalama:
                    oyalama.cancel()
            for u in sonuc.get("kaynaklar", []):
                if u.startswith("http") and u not in self.bulunan_kaynaklar:
                    self.bulunan_kaynaklar.append(u)
            self._tur_aramalari.append({"sorgu": args.get("sorgu", ""), "bulundu": bool(sonuc.get("bulundu")),
                                        "onayli": sonuc.get("yontem") == "onayli_bilgi",
                                        "kaynaklar": [u for u in sonuc.get("kaynaklar", []) if isinstance(u, str)]})
            return sonuc
        if fc.name == "bilgi_gonder":
            azami = int(os.getenv("GORUSME_BASI_AZAMI_EPOSTA", "2"))
            if self.gonderilen_bilgi >= azami:
                return {"durum": "hata", "mesaj": f"Bir görüşmede en fazla {azami} e-posta gönderilebilir."}
            if not self.bulunan_kaynaklar:
                return {"durum": "hata", "mesaj": "Önce sitede arama yapmadan bilgi e-postası gönderilemez."}
            sonuc = await asyncio.to_thread(
                bilgi_gonder, args.get("eposta", ""), args.get("konu", ""),
                args.get("ozet", ""), self.bulunan_kaynaklar[-3:])
            if sonuc.get("durum") == "tamam":
                self.gonderilen_bilgi += 1
                self.eposta_soz_verildi = False
            return sonuc
        if fc.name == "not_birak":
            self.not_birakildi = True
            return await asyncio.to_thread(
                not_birak, args.get("ad_soyad", ""), args.get("eposta", ""),
                args.get("soru", ""), self.arayan_no)
        if fc.name == "gorusmeyi_bitir":
            # Veda cümlesinin çalınması için kısa süre bekleyip bitir
            asyncio.get_running_loop().call_later(4.0, self.bitti.set)
            return {"durum": "tamam"}
        return {"hata": f"bilinmeyen araç: {fc.name}"}

    # ---------------- ana döngü ----------------
    async def calistir(self,
                       ses_girisi: AsyncIterator[bytes],
                       ses_cikisi: Callable[[bytes], None],
                       kesinti: Callable[[], None] = lambda: None,
                       azami_sure: float | None = None,
                       metin_girisi: AsyncIterator[str] | None = None,
                       acilis: str = "(Telefon çağrısı bağlandı. Arayanı kuralda yazdığı gibi karşıla.)"):
        """ses_girisi: 16 kHz PCM16 parçaları; ses_cikisi: 24 kHz PCM16 parçalarını çalar;
        kesinti: arayan sözünü kestiğinde çalınmakta olan sesi temizler.
        metin_girisi: (isteğe bağlı) yazılı mesajlar; web sayfasında sesle birlikte kullanılır."""
        azami_sure = azami_sure or float(os.getenv("AZAMI_GORUSME_SN", "600"))
        self._ses_cikisi = ses_cikisi
        if self.arayan_no:
            self._log("SİSTEM", f"arayan: {self.arayan_no}")

        async with self.client.aio.live.connect(model=self.model, config=self._config()) as session:

            async def gonder():
                async for parca in ses_girisi:
                    if self.bitti.is_set():
                        break
                    await session.send_realtime_input(
                        audio=types.Blob(data=parca, mime_type="audio/pcm;rate=16000"))

            async def gecikmeli_uyari(uyari: str, zaman: float):
                await asyncio.sleep(float(os.getenv("UYARI_GECIKME_SN", "2.5")))
                if self.bitti.is_set() or self._son_arac_zamani >= zaman:
                    return   # bu arada araç çağrıldı, uyarı gereksiz
                self._log("SİSTEM", "modele uyarı gönderildi: " + uyari[19:70])
                try:
                    await session.send_realtime_input(text=uyari)
                except Exception as e:
                    self._log("SİSTEM", "uyarı gönderilemedi: " + repr(e)[:80])

            async def al():
                giris, cikis = [], []
                tur_arac = False          # bu turda araç çağrıldı mı
                uyari_sayisi = 0          # sonsuz döngüye girmemek için
                while not self.bitti.is_set():
                    async for msg in session.receive():
                        if msg.data:
                            ses_cikisi(msg.data)
                        sc = msg.server_content
                        if sc:
                            if sc.interrupted:
                                kesinti()
                            if sc.input_transcription and sc.input_transcription.text:
                                giris.append(sc.input_transcription.text)
                            if sc.output_transcription and sc.output_transcription.text:
                                cikis.append(sc.output_transcription.text)
                            if sc.turn_complete:
                                soylenen = "".join(cikis).strip()
                                self._log("ARAYAN", "".join(giris).strip())
                                self._log("ASİSTAN", soylenen)
                                self._tur_kaydet(soylenen)
                                giris, cikis = [], []
                                uyari = None
                                if EPOSTA_SOZU.search(soylenen) and not tur_arac:
                                    self.eposta_soz_verildi = True
                                    uyari = EPOSTA_UYARISI
                                elif NOT_SOZU.search(soylenen) and not self.not_birakildi:
                                    self.not_soz_verildi = True
                                    uyari = NOT_UYARISI
                                elif ARAMA_SOZU.search(soylenen) and not tur_arac:
                                    uyari = ARAMA_UYARISI
                                if uyari and uyari_sayisi < 4:
                                    uyari_sayisi += 1
                                    # Araç çağrısı tur bittikten hemen sonra da gelebilir; biraz bekle
                                    asyncio.create_task(gecikmeli_uyari(uyari, asyncio.get_running_loop().time()))
                                tur_arac = False
                        if msg.tool_call:
                            tur_arac = True
                            self._son_arac_zamani = asyncio.get_running_loop().time()
                            yanitlar = []
                            for fc in msg.tool_call.function_calls:
                                sonuc = await self._arac_calistir(fc)
                                yanitlar.append(types.FunctionResponse(
                                    id=fc.id, name=fc.name, response=sonuc))
                            await session.send_tool_response(function_responses=yanitlar)
                        if msg.go_away:
                            self._log("SİSTEM", "sunucu oturumu kapatıyor")
                            self.bitti.set()

            async def yazili():
                async for metin in metin_girisi:
                    if self.bitti.is_set():
                        break
                    metin = metin.strip()[:1000]
                    if metin:
                        self._log("ARAYAN", metin)
                        await session.send_realtime_input(text=metin)

            # Asistanın ilk selamı vermesi için tetik
            await session.send_realtime_input(text=acilis)

            gorevler = [asyncio.create_task(gonder()), asyncio.create_task(al()),
                        asyncio.create_task(self.bitti.wait())]
            if metin_girisi is not None:
                gorevler.append(asyncio.create_task(yazili()))
            try:
                done, _ = await asyncio.wait(gorevler, timeout=azami_sure,
                                             return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    self._log("SİSTEM", "azami görüşme süresi doldu")
                for g in done:
                    if not g.cancelled() and g.exception():
                        self._log("HATA", repr(g.exception()))
            finally:
                self.bitti.set()
                for g in gorevler:
                    g.cancel()
                await asyncio.gather(*gorevler, return_exceptions=True)
        if (self.not_soz_verildi and not self.not_birakildi) or self.eposta_soz_verildi:
            self._log("SİSTEM", "söz verilen not/e-posta yapılmadı; görüşme dökümü sekreterliğe gönderiliyor")
            await asyncio.to_thread(dokum_gonder, "\n".join(self.dokum), self.arayan_no)
        self._log("SİSTEM", "görüşme bitti")
