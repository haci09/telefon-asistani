"""Üniversite dizininde Gemini destekli arama.

1. Kelime araması (SQLite FTS5) + anlam araması (Gemini Embedding) birlikte çalışır,
   sonuçlar Reciprocal Rank Fusion ile birleştirilir.
2. En iyi parçaları bir Gemini metin modeli (okuyucu) okur; bugünün tarihine göre
   doğru dönemi seçip kısa, kaynaklı bir cevap çıkarır.

Dizinde sadece universite.edu.tr ve alt alan adlarındaki sayfalar bulunduğundan arama bu sitelerle sınırlıdır.
Gemini'ye ulaşılamazsa sadece kelime aramasının sonuçları döner (asistan çalışmaya devam eder).
"""
import json
import os
import re
import sqlite3
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path

import numpy as np
from google import genai
from google.genai import types

from dizin import Dizin
from metin import fts_query

EMBED_MODEL = os.getenv("EMBED_MODELI", "gemini-embedding-001")
EMBED_BOYUT = 768
GUNLER = ["Pazartesi", "Salı", "Çarşamba", "Perşembe", "Cuma", "Cumartesi", "Pazar"]

VEKTOR_SEMA = "CREATE TABLE IF NOT EXISTS vektor (parca_id INTEGER PRIMARY KEY, v BLOB NOT NULL)"

OKUYUCU_TALIMAT = """Sen Üniversite web sitelerinden alınmış metin parçalarını okuyan bir yardımcısın.
Bugün: {tarih}. Akademik yıl eylülde başlar; güz dönemi eylül–ocak, bahar dönemi şubat–haziran, yaz okulu temmuz–ağustos.

Soru: {soru}

Kurallar:
- SADECE aşağıdaki parçalarda yazan bilgiyi kullan. Tahmin etme, parçalarda olmayanı ekleme.
- Soru dönem belirtmiyorsa bugünden sonraki en yakın tarihi/dönemi ver; geçmiş tarih soruluyorsa geçmiş olduğunu belirt.
- Geçmiş akademik yıllara ait bilgiyi güncel bilgi gibi verme.
- Cevap telefonda sesli okunacak: Türkçe, en fazla 2-3 kısa cümle, tarihleri açıkça yaz (ör. "12 Şubat 2027").
- "kaynaklar" listesine yalnızca cevabı aldığın parçaların URL'lerini yaz.
- Cevap parçalarda yoksa "bulundu": false yap ve "cevap" alanına kısaca neyin bulunamadığını yaz.

Parçalar:
{parcalar}
"""

CEVAP_SEMASI = types.Schema(
    type="OBJECT",
    properties={
        "bulundu": types.Schema(type="BOOLEAN"),
        "cevap": types.Schema(type="STRING"),
        "kaynaklar": types.Schema(type="ARRAY", items=types.Schema(type="STRING")),
    },
    required=["bulundu", "cevap", "kaynaklar"],
)


def bugun_metni(t: datetime | None = None) -> str:
    t = t or datetime.now()
    return f"{t.day:02d}.{t.month:02d}.{t.year} {GUNLER[t.weekday()]}"


def _istemci(zaman_asimi_ms: int | None = None, deneme: int | None = None) -> genai.Client:
    """Telefon görüşmesi sırasında arama asla uzun sürmemeli: kısa zaman aşımı, yeniden deneme yok."""
    secenek = {"api_version": os.getenv("GEMINI_API_SURUM", "v1beta")}
    if zaman_asimi_ms:
        secenek["timeout"] = zaman_asimi_ms
    if deneme:
        secenek["retry_options"] = types.HttpRetryOptions(attempts=deneme)
    return genai.Client(api_key=os.environ["GEMINI_API_KEY"].strip(), http_options=secenek)


# ---------------------------------------------------------------- anlam dizini
VARSAYILAN_ONCELIK = "bilmuh.universite.edu.tr,akademik-takvim,oidb.universite.edu.tr,ogrenci,yonetmelik,staj,yonerge,sss"


def _oncelik_ifadesi() -> tuple[str, list[str]]:
    """Öncelikli adreslerin önce işlenmesi için SQL CASE ifadesi (ORTAM: ONCELIKLI_ADRESLER)."""
    desenler = [d.strip() for d in os.getenv("ONCELIKLI_ADRESLER", VARSAYILAN_ONCELIK).split(",") if d.strip()]
    if not desenler:
        return "0", []
    kosullar = " ".join(f"WHEN s.url LIKE ? THEN {i}" for i in range(len(desenler)))
    return f"CASE {kosullar} ELSE {len(desenler)} END", [f"%{d}%" for d in desenler]


def vektorleri_olustur(dizin_yolu: str | Path, parti: int = 50, bekleme: float = 0.7,
                       istemci: genai.Client | None = None, yazdir=print) -> int:
    """Vektörü olmayan parçalar için embedding hesaplar (kaldığı yerden devam eder).

    * Şablon (tekrar eden) parçalar atlanır.
    * Aynı metne sahip parçalar için Gemini'ye tek istek gider, vektör hepsine yazılır.
    * Önce öncelikli adresler (bölüm, öğrenci işleri, akademik takvim...) işlenir.
    Dönüş: Gemini'den alınan yeni vektör sayısı."""
    from dizin import Dizin
    Dizin(dizin_yolu).close()                 # şema göçü (ozet/sablon sütunları) yapılmış olsun
    db = sqlite3.connect(dizin_yolu, timeout=30)
    db.execute(VEKTOR_SEMA)
    # 1) Aynı metnin vektörü başka bir parçada zaten varsa kopyala (Gemini'ye gitmeden)
    db.execute("DROP TABLE IF EXISTS temp.ozet_vektor")
    db.execute("""CREATE TEMP TABLE ozet_vektor AS
                  SELECT p.ozet AS ozet, MIN(v.parca_id) AS pid
                  FROM vektor v JOIN parca p ON p.id = v.parca_id GROUP BY p.ozet""")
    db.execute("CREATE INDEX temp.ozet_vektor_i ON ozet_vektor(ozet)")
    kopya = db.execute("""
        INSERT OR IGNORE INTO vektor(parca_id, v)
        SELECT p.id, v.v FROM parca p
        JOIN ozet_vektor ov ON ov.ozet = p.ozet
        JOIN vektor v ON v.parca_id = ov.pid
        WHERE p.sablon = 0 AND NOT EXISTS (SELECT 1 FROM vektor x WHERE x.parca_id = p.id)
    """).rowcount
    db.commit()
    if kopya:
        yazdir(f"Anlam dizini: {kopya} parça, aynı metnin mevcut vektöründen kopyalandı.")
    # 2) Eksik metinler (her farklı metin bir kez), öncelik sırasıyla
    ifade, degerler = _oncelik_ifadesi()
    gruplar = db.execute(f"""
        SELECT p.ozet, MIN(p.id), MIN({ifade}) AS onc
        FROM parca p JOIN sayfa s ON s.id = p.sayfa_id
        WHERE p.sablon = 0 AND p.id NOT IN (SELECT parca_id FROM vektor)
        GROUP BY p.ozet ORDER BY onc, MIN(p.id)""", degerler).fetchall()
    if not gruplar:
        db.close()
        yazdir("Anlam dizini güncel.")
        return 0
    oncelikli = sum(1 for g in gruplar if g[2] < len(degerler))
    c = istemci or _istemci()
    yazdir(f"Anlam dizini: {len(gruplar)} farklı metin için vektör hesaplanacak "
           f"(önce {oncelikli} öncelikli metin).")
    tamam = 0
    for i in range(0, len(gruplar), parti):
        grup = gruplar[i:i + parti]
        satirlar = [db.execute("SELECT COALESCE(s.baslik,''), p.metin FROM parca p "
                               "JOIN sayfa s ON s.id = p.sayfa_id WHERE p.id = ?", (g[1],)).fetchone()
                    for g in grup]
        metinler = [f"{b}\n{m}"[:2000] for b, m in satirlar]
        for deneme in range(6):
            try:
                r = c.models.embed_content(
                    model=EMBED_MODEL, contents=metinler,
                    config=types.EmbedContentConfig(task_type="RETRIEVAL_DOCUMENT",
                                                    output_dimensionality=EMBED_BOYUT))
                break
            except Exception as e:  # kota (429) veya geçici hata: bekleyip tekrar dene
                bekle = 15 * (deneme + 1)
                yazdir(f"  embedding hatası ({str(e)[:60]}), {bekle} sn sonra tekrar...")
                time.sleep(bekle)
        else:
            yazdir("  vazgeçildi; kalan metinler bir sonraki çalıştırmada tamamlanır.")
            break
        if len(r.embeddings) != len(grup):
            raise RuntimeError(f"{EMBED_MODEL} {len(grup)} metin için {len(r.embeddings)} vektör döndü")
        for (ozet, _, _), e in zip(grup, r.embeddings):
            v = np.asarray(e.values, dtype=np.float32)
            v /= (np.linalg.norm(v) or 1.0)
            # aynı metne sahip (şablon olmayan) bütün parçalara aynı vektör
            db.execute("""INSERT OR REPLACE INTO vektor(parca_id, v)
                          SELECT id, ? FROM parca WHERE ozet = ? AND sablon = 0""", (v.tobytes(), ozet))
        tamam += len(grup)
        if (i // parti) % 20 == 0:
            db.execute("INSERT INTO meta(anahtar, deger) VALUES ('vektor_surum', '1') "
                       "ON CONFLICT(anahtar) DO UPDATE SET deger = CAST(deger AS INTEGER) + 1")
            yazdir(f"  {tamam}/{len(gruplar)}")
        db.commit()
        time.sleep(bekleme)
    db.execute("INSERT INTO meta(anahtar, deger) VALUES ('vektor_surum', '1') "
               "ON CONFLICT(anahtar) DO UPDATE SET deger = CAST(deger AS INTEGER) + 1")
    db.commit()
    db.close()
    yazdir(f"Anlam dizini: {tamam} yeni vektör hesaplandı.")
    return tamam


def vektorleri_tasi(yeni_db: str | Path, eski_db: str | Path) -> int:
    """Yeniden taramada metni değişmeyen parçaların vektörlerini eski dizinden kopyalar."""
    if not Path(eski_db).exists():
        return 0
    db = sqlite3.connect(yeni_db)
    db.execute(VEKTOR_SEMA)
    db.execute("ATTACH DATABASE ? AS eski", (str(eski_db),))
    try:
        db.execute("SELECT 1 FROM eski.vektor LIMIT 1")
    except sqlite3.OperationalError:
        db.close()
        return 0
    n = db.execute(
        """INSERT OR IGNORE INTO vektor(parca_id, v)
           SELECT p.id, ev.v FROM parca p
           JOIN eski.parca ep ON ep.metin = p.metin
           JOIN eski.vektor ev ON ev.parca_id = ep.id"""
    ).rowcount
    db.commit()
    db.close()
    return n


# ---------------------------------------------------------------- arama
class Arastirmaci:
    def __init__(self, dizin_yolu: str | Path | None = None, istemci: genai.Client | None = None):
        self.dizin_yolu = str(dizin_yolu or os.getenv("DIZIN_DOSYASI", "veri/dizin.db"))
        self._istemci = istemci
        self._vektor_onbellek = None   # (sürüm anahtarı, ids, matris)
        # Okuyucu modeller, öncelik sırasıyla. Ön eksiz ad = Gemini; diğerleri OpenAI uyumlu servisler:
        #   openai:<model>   deepseek:<model>   yerel:<model>  (Ollama / vLLM vb., YEREL_LLM_URL)
        # Anahtarı/adresi tanımlı olmayan servisler atlanır.
        self.okuyucu_modeller = [m for m in (x.strip() for x in os.getenv(
            "ARAMA_MODELI", "gemini-3.5-flash-lite,gemma-4-26b-a4b-it,gemini-3.5-flash").split(","))
            if m and self._servis_hazir(m)]
        # Telefonda arayan beklediği için okuyucunun toplam süresi sınırlı; bir model yavaşsa
        # KADEME saniye sonra sıradaki de paralel başlatılır, ilk gelen geçerli cevap kullanılır.
        self.toplam_sure = float(os.getenv("OKUYUCU_TOPLAM_SURE_SN", "25"))
        self.kademe = float(os.getenv("OKUYUCU_KADEME_SN", "4"))

    SERVISLER = {
        "openai": ("https://api.openai.com/v1", "OPENAI_API_KEY"),
        "deepseek": ("https://api.deepseek.com", "DEEPSEEK_API_KEY"),
        "yerel": (None, "YEREL_LLM_ANAHTAR"),
    }

    @classmethod
    def _servis_hazir(cls, model: str) -> bool:
        servis = model.split(":", 1)[0] if ":" in model else "gemini"
        if servis == "gemini":
            return True
        if servis not in cls.SERVISLER:
            print(f"[arama] bilinmeyen servis atlandı: {model}")
            return False
        if servis == "yerel":
            return bool(os.getenv("YEREL_LLM_URL"))
        return bool(os.getenv(cls.SERVISLER[servis][1]))

    @property
    def istemci(self) -> genai.Client:
        if self._istemci is None:
            self._istemci = _istemci(zaman_asimi_ms=int(os.getenv("ARAMA_ZAMAN_ASIMI_MS", "12000")), deneme=1)
        return self._istemci

    # --- aday parçalar
    def _kelime_adaylari(self, db, soru: str, n: int) -> list[int]:
        q = fts_query(soru)
        if not q:
            return []
        return [r[0] for r in db.execute(
            """SELECT f.rowid FROM parca_fts f JOIN parca p ON p.id = f.rowid
               WHERE parca_fts MATCH ? AND p.sablon = 0
               ORDER BY bm25(parca_fts, 1.0, 2.0) LIMIT ?""",
            (q, n)).fetchall()]

    def _vektorler(self, db):
        """Vektörleri belleğe yükler; sadece anlam dizini değiştiğinde (meta 'vektor_surum') yeniden yükler.
        Tarama dizine yazarken her aramada yeniden yükleme yapılmaz."""
        db.execute(VEKTOR_SEMA)
        try:
            surum = db.execute("SELECT deger FROM meta WHERE anahtar='vektor_surum'").fetchone()
        except sqlite3.OperationalError:
            surum = None
        anahtar = (surum[0] if surum else None,
                   db.execute("SELECT COUNT(*) FROM vektor").fetchone()[0] if not surum else None)
        if self._vektor_onbellek and self._vektor_onbellek[0] == anahtar:
            return self._vektor_onbellek[1:]
        try:
            rows = db.execute("""SELECT v.parca_id, v.v FROM vektor v JOIN parca p ON p.id = v.parca_id
                                 WHERE p.sablon = 0""").fetchall()
        except sqlite3.OperationalError:   # eski dizin: sablon sütunu yok
            rows = db.execute("SELECT parca_id, v FROM vektor").fetchall()
        if not rows:
            self._vektor_onbellek = (anahtar, [], None)
        else:
            ids = [r[0] for r in rows]
            mat = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), -1)
            self._vektor_onbellek = (anahtar, ids, mat)
        return self._vektor_onbellek[1:]

    def _anlam_adaylari(self, db, soru: str, n: int) -> list[int]:
        ids, mat = self._vektorler(db)
        if mat is None:
            return []
        r = self.istemci.models.embed_content(
            model=EMBED_MODEL, contents=[soru],
            config=types.EmbedContentConfig(task_type="RETRIEVAL_QUERY", output_dimensionality=EMBED_BOYUT))
        q = np.asarray(r.embeddings[0].values, dtype=np.float32)
        q /= (np.linalg.norm(q) or 1.0)
        skor = mat @ q
        en_iyi = np.argsort(-skor)[:n]
        return [ids[i] for i in en_iyi]

    def adaylar(self, soru: str, n: int = 10) -> tuple[list[dict], str]:
        """Kelime + anlam aramasını birleştirir. Dönüş: (parçalar, kullanılan yöntem)."""
        if not Path(self.dizin_yolu).exists():
            return [], "dizin yok"
        db = sqlite3.connect(self.dizin_yolu)
        try:
            kelime = self._kelime_adaylari(db, soru, 20)
            yontem = "kelime"
            try:
                anlam = self._anlam_adaylari(db, soru, 20)
                if anlam:
                    yontem = "kelime+anlam"
            except Exception as e:
                print(f"[arama] anlam araması yapılamadı: {str(e)[:80]}")
                anlam = []
            # Reciprocal Rank Fusion
            puan: dict[int, float] = {}
            for liste in (kelime, anlam):
                for sira, pid in enumerate(liste):
                    puan[pid] = puan.get(pid, 0.0) + 1.0 / (60 + sira)
            secilen = sorted(puan, key=puan.get, reverse=True)[:n]
            sonuc = []
            for pid in secilen:
                row = db.execute(
                    "SELECT s.url, s.baslik, s.tur, p.metin FROM parca p JOIN sayfa s ON s.id=p.sayfa_id WHERE p.id=?",
                    (pid,)).fetchone()
                if row:
                    sonuc.append({"url": row[0], "baslik": row[1] or "", "tur": row[2], "metin": row[3][:900]})
            return sonuc, yontem
        finally:
            db.close()

    # --- okuyucu
    def _gemini_oku(self, model: str, istem: str) -> dict:
        r = self.istemci.models.generate_content(
            model=model, contents=istem,
            config=types.GenerateContentConfig(
                response_mime_type="application/json", response_schema=CEVAP_SEMASI, temperature=0.1))
        return json.loads(r.text)

    def _openai_uyumlu_oku(self, servis: str, model: str, istem: str) -> dict:
        import httpx
        taban, anahtar_adi = self.SERVISLER[servis]
        if servis == "yerel":
            taban = os.environ["YEREL_LLM_URL"].rstrip("/")
        basliklar = {"Content-Type": "application/json"}
        if os.getenv(anahtar_adi):
            basliklar["Authorization"] = f"Bearer {os.environ[anahtar_adi].strip()}"
        govde = {
            "model": model, "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": "Sadece geçerli bir JSON nesnesi döndür: "
                 '{"bulundu": true/false, "cevap": "...", "kaynaklar": ["url", ...]}'},
                {"role": "user", "content": istem},
            ],
        }
        r = httpx.post(f"{taban}/chat/completions", json=govde, headers=basliklar,
                       timeout=self.toplam_sure + 2)
        r.raise_for_status()
        icerik = r.json()["choices"][0]["message"]["content"]
        icerik = re.sub(r"^```(?:json)?|```$", "", icerik.strip()).strip()   # bazı modeller kod bloğuna sarar
        return json.loads(icerik)

    def _tek_okuyucu(self, model: str, istem: str) -> dict:
        if ":" in model:
            servis, ad = model.split(":", 1)
            veri = self._openai_uyumlu_oku(servis, ad, istem)
        else:
            veri = self._gemini_oku(model, istem)
        if not isinstance(veri, dict) or "cevap" not in veri:
            raise ValueError("geçersiz cevap biçimi")
        veri["okuyucu"] = model
        return veri

    def oku(self, soru: str, parcalar: list[dict]) -> dict:
        """Okuyucu modelleri öncelik sırasıyla, kademeli paralel çalıştırır; toplam süre sınırlıdır."""
        if not self.okuyucu_modeller:
            raise RuntimeError("tanımlı okuyucu model yok")
        metin = "\n\n".join(
            f"[{i}] URL: {p['url']}\nBaşlık: {p['baslik']}" + ("  (ESKİ YIL)" if p.get("eski_yil") else "")
            + f"\n{p['metin']}" for i, p in enumerate(parcalar, 1))
        istem = OKUYUCU_TALIMAT.format(tarih=bugun_metni(), soru=soru, parcalar=metin)

        havuz = ThreadPoolExecutor(max_workers=len(self.okuyucu_modeller))
        sira = list(self.okuyucu_modeller)
        calisan: dict = {}
        bitis = time.monotonic() + self.toplam_sure
        son_hata: Exception | None = None

        def baslat():
            if sira:
                m = sira.pop(0)
                calisan[havuz.submit(self._tek_okuyucu, m, istem)] = m

        try:
            baslat()
            while calisan:
                kalan = bitis - time.monotonic()
                if kalan <= 0:
                    raise TimeoutError(f"okuyucular {self.toplam_sure:.0f} sn içinde cevap vermedi")
                biten, _ = wait(list(calisan), timeout=min(self.kademe, kalan), return_when=FIRST_COMPLETED)
                if not biten:
                    baslat()                       # yavaş: sıradakini de paralel başlat
                    continue
                for f in biten:
                    m = calisan.pop(f)
                    try:
                        veri = f.result()
                    except Exception as e:
                        son_hata = e
                        print(f"[arama] {m} kullanılamadı ({str(e)[:40]}), sıradaki deneniyor")
                        baslat()                   # hata: sıradakini hemen başlat
                        continue
                    gecerli = {p["url"] for p in parcalar}
                    veri["kaynaklar"] = list(dict.fromkeys(      # uydurma bağlantı olmasın
                        u for u in veri.get("kaynaklar", []) if u in gecerli))
                    return veri
            raise son_hata or RuntimeError("okuyucu cevap vermedi")
        finally:
            havuz.shutdown(wait=False, cancel_futures=True)   # geç kalanlar arka planda biter, beklenmez

    def ara(self, soru: str) -> dict:
        from asistan import yila_gore_sirala  # döngüsel içe aktarmayı önlemek için burada
        parcalar, yontem = self.adaylar(soru)
        if not parcalar:
            return {"bulundu": False, "cevap": "Sitede bu konuda bir şey bulunamadı.", "kaynaklar": [],
                    "yontem": yontem}
        parcalar = yila_gore_sirala(parcalar)
        try:
            veri = self.oku(soru, parcalar)
            veri["yontem"] = f"{yontem}+okuyucu({veri.get('okuyucu')})"
            return veri
        except Exception as e:
            print(f"[arama] okuyucu model çalışmadı, ham sonuçlar veriliyor: {str(e)[:80]}")
            return {"bulundu": True, "yontem": yontem,
                    "cevap": "Okuyucu model yanıt vermedi; aşağıdaki parçalardan cevabı sen çıkar.",
                    "kaynaklar": list(dict.fromkeys(p["url"] for p in parcalar[:4] if not p.get("eski_yil"))),
                    "parcalar": [{k: p[k] for k in ("url", "metin")} | {"eski_yil": p.get("eski_yil", False)}
                                 for p in parcalar[:4]]}


if __name__ == "__main__":
    import sys

    from dotenv import load_dotenv
    load_dotenv(Path(__file__).with_name(".env"), override=True)
    if len(sys.argv) > 1 and sys.argv[1] == "--temizle":
        from dizin import Dizin
        d = Dizin(os.getenv("DIZIN_DOSYASI", "veri/dizin.db"))
        t = time.time()
        r = d.temizle()
        d.close()
        print(f"Tekrar eden parçalar işaretlendi: {r['sablon']} / {r['toplam']} parça aramadan çıkarıldı, "
              f"{r['kalan']} parça kaldı (%{100 * r['sablon'] / max(r['toplam'], 1):.0f} azalma, "
              f"{time.time() - t:.0f} sn).")
    elif len(sys.argv) > 1 and sys.argv[1] == "--vektor":
        vektorleri_olustur(os.getenv("DIZIN_DOSYASI", "veri/dizin.db"))
    elif len(sys.argv) > 1:
        t = time.time()
        print(json.dumps(Arastirmaci().ara(" ".join(sys.argv[1:])), ensure_ascii=False, indent=2))
        print(f"({time.time() - t:.1f} sn)")
    else:
        print("Kullanım: python arama.py --temizle | --vektor | <soru>")
