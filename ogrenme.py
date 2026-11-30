"""Görüşmelerden öğrenme: soru-cevap kayıtları, kullanıcı oyları ve onaylı bilgiler.

Akış:
  1. Sitede arama gerektiren her tur `soru_cevap` tablosuna yazılır.
     Arama cevap bulduysa durum 'bekliyor' (onay bekliyor), bulamadıysa 'cevapsiz'.
  2. Web sayfasındaki 👍/👎 oyları aynı kayda işlenir.
  3. Panelde onaylanan (gerekirse düzeltilen) ya da cevapsız soruya elle yazılan cevaplar
     `ogrenilen` tablosuna eklenir. Asistan her görüşmenin başında bunları talimatına alır.

Veritabanı: veri/ogrenme.db (OGRENME_DB ile değiştirilebilir). Kişisel veri içerebilir, sunucuda kalır.
"""
import json
import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

SEMA = """
CREATE TABLE IF NOT EXISTS soru_cevap (
    id         INTEGER PRIMARY KEY,
    zaman      TEXT NOT NULL,
    kaynak     TEXT NOT NULL,            -- web / telefon numarası
    soru       TEXT NOT NULL,
    cevap      TEXT NOT NULL,
    sorgular   TEXT NOT NULL DEFAULT '[]',  -- site_ara sorguları (JSON)
    kaynaklar  TEXT NOT NULL DEFAULT '[]',  -- bulunan sayfa adresleri (JSON)
    bulundu    INTEGER NOT NULL DEFAULT 0,
    oy         INTEGER,                  -- 1 / -1 / NULL
    durum      TEXT NOT NULL,            -- bekliyor / cevapsiz / onaylandi / reddedildi
    islem_zamani TEXT
);
CREATE INDEX IF NOT EXISTS soru_cevap_durum ON soru_cevap(durum);
CREATE TABLE IF NOT EXISTS ogrenilen (
    id         INTEGER PRIMARY KEY,
    soru       TEXT NOT NULL,
    cevap      TEXT NOT NULL,
    kayit_id   INTEGER REFERENCES soru_cevap(id),
    zaman      TEXT NOT NULL,
    aktif      INTEGER NOT NULL DEFAULT 1
);
"""

DURUMLAR = ("bekliyor", "cevapsiz", "onaylandi", "reddedildi")
_kilit = threading.Lock()


def _simdi() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Ogrenme:
    def __init__(self, yol: str | None = None):
        self.yol = Path(yol or os.getenv("OGRENME_DB", "veri/ogrenme.db"))
        self.yol.parent.mkdir(parents=True, exist_ok=True)
        with self._baglan() as db:
            db.executescript(SEMA)

    def _baglan(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.yol, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    # ---------- görüşme sırasında ----------
    def kaydet(self, kaynak: str, soru: str, cevap: str, aramalar: list[dict]) -> int | None:
        """Bir turu kaydeder; arama yoksa kaydetmez. Kayıt numarasını döner."""
        soru, cevap = (soru or "").strip(), (cevap or "").strip()
        if not aramalar or not soru or not cevap:
            return None
        bulundu = any(a.get("bulundu") for a in aramalar)
        kaynaklar: list[str] = []
        for a in aramalar:
            for u in a.get("kaynaklar") or []:
                if isinstance(u, str) and u not in kaynaklar:
                    kaynaklar.append(u)
        sorgular = [a.get("sorgu", "") for a in aramalar]
        with _kilit, self._baglan() as db:
            cur = db.execute(
                "INSERT INTO soru_cevap (zaman, kaynak, soru, cevap, sorgular, kaynaklar, bulundu, durum) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (_simdi(), kaynak, soru[:2000], cevap[:4000], json.dumps(sorgular, ensure_ascii=False),
                 json.dumps(kaynaklar[:10], ensure_ascii=False), int(bulundu),
                 "bekliyor" if bulundu else "cevapsiz"))
            return cur.lastrowid

    def oy_ver(self, kayit_id: int, oy: int) -> bool:
        if oy not in (1, -1, 0):
            return False
        with _kilit, self._baglan() as db:
            return db.execute("UPDATE soru_cevap SET oy=? WHERE id=?",
                              (oy or None, kayit_id)).rowcount == 1

    # ---------- panel ----------
    def kayitlar(self, durum: str | None = None, sinir: int = 200) -> list[dict]:
        with self._baglan() as db:
            if durum:
                rows = db.execute("SELECT * FROM soru_cevap WHERE durum=? ORDER BY id DESC LIMIT ?",
                                  (durum, sinir)).fetchall()
            else:
                rows = db.execute("SELECT * FROM soru_cevap ORDER BY id DESC LIMIT ?", (sinir,)).fetchall()
        cikti = []
        for r in rows:
            d = dict(r)
            d["sorgular"] = json.loads(d["sorgular"])
            d["kaynaklar"] = json.loads(d["kaynaklar"])
            cikti.append(d)
        return cikti

    def sayilar(self) -> dict:
        with self._baglan() as db:
            s = {d: 0 for d in DURUMLAR}
            for r in db.execute("SELECT durum, COUNT(*) n FROM soru_cevap GROUP BY durum"):
                s[r["durum"]] = r["n"]
            s["ogrenilen"] = db.execute("SELECT COUNT(*) FROM ogrenilen WHERE aktif=1").fetchone()[0]
        return s

    def onayla(self, kayit_id: int, soru: str | None = None, cevap: str | None = None) -> int | None:
        """Kaydı onaylar (düzeltilmiş soru/cevapla) ve öğrenilen bilgilere ekler."""
        with _kilit, self._baglan() as db:
            r = db.execute("SELECT * FROM soru_cevap WHERE id=?", (kayit_id,)).fetchone()
            if not r:
                return None
            soru = (soru or r["soru"]).strip()
            cevap = (cevap or "").strip() or (r["cevap"] if r["durum"] != "cevapsiz" else "")
            if not soru or not cevap:
                return None
            db.execute("UPDATE soru_cevap SET durum='onaylandi', islem_zamani=? WHERE id=?",
                       (_simdi(), kayit_id))
            cur = db.execute("INSERT INTO ogrenilen (soru, cevap, kayit_id, zaman) VALUES (?,?,?,?)",
                             (soru[:500], cevap[:2000], kayit_id, _simdi()))
            return cur.lastrowid

    def reddet(self, kayit_id: int) -> bool:
        with _kilit, self._baglan() as db:
            return db.execute("UPDATE soru_cevap SET durum='reddedildi', islem_zamani=? WHERE id=?",
                              (_simdi(), kayit_id)).rowcount == 1

    def ogrenilenler(self, sadece_aktif: bool = True) -> list[dict]:
        with self._baglan() as db:
            q = "SELECT * FROM ogrenilen" + (" WHERE aktif=1" if sadece_aktif else "") + " ORDER BY id DESC"
            return [dict(r) for r in db.execute(q)]

    def ogrenilen_ekle(self, soru: str, cevap: str) -> int | None:
        soru, cevap = soru.strip(), cevap.strip()
        if not soru or not cevap:
            return None
        with _kilit, self._baglan() as db:
            return db.execute("INSERT INTO ogrenilen (soru, cevap, zaman) VALUES (?,?,?)",
                              (soru[:500], cevap[:2000], _simdi())).lastrowid

    def ogrenilen_guncelle(self, oid: int, soru: str, cevap: str) -> bool:
        soru, cevap = soru.strip(), cevap.strip()
        if not soru or not cevap:
            return False
        with _kilit, self._baglan() as db:
            return db.execute("UPDATE ogrenilen SET soru=?, cevap=?, zaman=? WHERE id=?",
                              (soru[:500], cevap[:2000], _simdi(), oid)).rowcount == 1

    def ogrenilen_kaldir(self, oid: int) -> bool:
        with _kilit, self._baglan() as db:
            return db.execute("UPDATE ogrenilen SET aktif=0 WHERE id=?", (oid,)).rowcount == 1

    def eslesen(self, *metinler: str) -> dict | None:
        """Sorgu ya da soru, onaylı bir sorunun bütün anlamlı kelimelerini içeriyorsa o bilgiyi döner.

        Kelimeler ilk 5 harfe göre karşılaştırılır (kayıt / kayıtları / kayıtlar aynı sayılır).
        Bütün kelimelerin eşleşmesi aranır: "güz dönemi ders kayıt" sorusu "bahar dönemi ders kayıt"
        bilgisiyle eşleşmez.
        """
        from metin import tokens
        kok = lambda t: t[:5]
        aranan = {kok(t) for m in metinler for t in tokens(m or "")}
        if not aranan:
            return None
        en_iyi = None
        for o in self.ogrenilenler():
            gerekli = {kok(t) for t in tokens(o["soru"])}
            if len(gerekli) >= 2 and gerekli <= aranan and (not en_iyi or len(gerekli) > en_iyi[0]):
                en_iyi = (len(gerekli), o)
        return en_iyi[1] if en_iyi else None

    def talimat_metni(self) -> str:
        """Sistem talimatına eklenecek onaylı bilgiler."""
        satirlar = [f"- Soru: {o['soru']}\n  Cevap: {o['cevap']}" for o in reversed(self.ogrenilenler())]
        return "\n".join(satirlar) if satirlar else "(Henüz onaylanmış bilgi yok.)"
