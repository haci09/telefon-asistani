"""Site içeriğinin SQLite FTS5 arama dizini."""
import hashlib
import sqlite3
from pathlib import Path

from metin import chunk, donem_ipuclari, fts_query, normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS sayfa (
    id INTEGER PRIMARY KEY,
    url TEXT UNIQUE NOT NULL,
    baslik TEXT,
    tur TEXT,              -- html | pdf | sss
    alinma TEXT DEFAULT (datetime('now','localtime'))
);
CREATE TABLE IF NOT EXISTS parca (
    id INTEGER PRIMARY KEY,
    sayfa_id INTEGER NOT NULL REFERENCES sayfa(id) ON DELETE CASCADE,
    metin TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (anahtar TEXT PRIMARY KEY, deger TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS parca_fts USING fts5(
    norm, baslik_norm, content='', tokenize='unicode61'
);
"""


def metin_ozeti(metin: str) -> str:
    return hashlib.sha1(metin.encode("utf-8")).hexdigest()


def arama_metni(parca: str) -> str:
    n = normalize(parca)
    return f"{n} {donem_ipuclari(n)}".strip()


class Dizin:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.db = sqlite3.connect(self.path, timeout=30)
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")  # tarama sürerken asistan okuyabilsin
        self.db.executescript(SCHEMA)
        self._goc()

    def _goc(self):
        """Eski dizinlere artımlı güncelleme için gereken sütunları ekler."""
        var = {r[1] for r in self.db.execute("PRAGMA table_info(sayfa)")}
        for ad, tip in (("etag", "TEXT"), ("son_degisiklik", "TEXT"), ("ozet", "TEXT"),
                        ("son_kontrol", "TEXT")):
            if ad not in var:
                self.db.execute(f"ALTER TABLE sayfa ADD COLUMN {ad} {tip}")
        # parça düzeyi: metin özeti (aynı metne tek vektör) ve şablon işareti (tekrar eden metin)
        pvar = {r[1] for r in self.db.execute("PRAGMA table_info(parca)")}
        if "ozet" not in pvar:
            self.db.execute("ALTER TABLE parca ADD COLUMN ozet TEXT")
        if "sablon" not in pvar:
            self.db.execute("ALTER TABLE parca ADD COLUMN sablon INTEGER NOT NULL DEFAULT 0")
        eksik = self.db.execute("SELECT 1 FROM parca WHERE ozet IS NULL LIMIT 1").fetchone()
        if eksik:
            self.db.create_function("metin_ozeti", 1, metin_ozeti, deterministic=True)
            self.db.execute("UPDATE parca SET ozet = metin_ozeti(metin) WHERE ozet IS NULL")
        self.db.execute("CREATE INDEX IF NOT EXISTS parca_ozet ON parca(ozet)")
        self.db.execute("CREATE INDEX IF NOT EXISTS parca_sayfa ON parca(sayfa_id)")
        self.db.commit()

    # --- meta (ör. vektör sürümü: arama önbelleğinin ne zaman yenileneceği)
    def meta_al(self, anahtar: str, varsayilan: str = "0") -> str:
        r = self.db.execute("SELECT deger FROM meta WHERE anahtar=?", (anahtar,)).fetchone()
        return r[0] if r else varsayilan

    def meta_artir(self, anahtar: str):
        self.db.execute("INSERT INTO meta(anahtar, deger) VALUES (?, '1') "
                        "ON CONFLICT(anahtar) DO UPDATE SET deger = CAST(deger AS INTEGER) + 1", (anahtar,))

    def temizle(self) -> dict:
        """Birebir tekrar eden parçaları (menüler, duyuru kutuları, alt bilgiler) şablon olarak işaretler.

        Her farklı metnin yalnızca ilk geçtiği parça aramada ve anlam dizininde kalır; diğer
        kopyalar dışlanır. Şablonların vektörleri silinir. Tarama yapmadan çalışır."""
        self.db.execute("UPDATE parca SET sablon = 0 WHERE sablon != 0")
        self.db.execute("""
            UPDATE parca SET sablon = 1
            WHERE id NOT IN (SELECT MIN(id) FROM parca GROUP BY ozet)""")
        try:
            self.db.execute("DELETE FROM vektor WHERE parca_id IN (SELECT id FROM parca WHERE sablon = 1)")
        except sqlite3.OperationalError:
            pass
        self.meta_artir("vektor_surum")
        self.db.commit()
        t = self.db.execute("SELECT COUNT(*), SUM(sablon) FROM parca").fetchone()
        return {"toplam": t[0], "sablon": t[1] or 0, "kalan": t[0] - (t[1] or 0)}

    def close(self):
        self.db.commit()
        self.db.close()

    def ekle(self, url: str, baslik: str, metin: str, tur: str = "html",
             etag: str | None = None, son_degisiklik: str | None = None, ozet: str | None = None) -> int:
        """Sayfayı parçalara bölüp dizine ekler; aynı URL varsa yeniler.

        Metin parçaları öncekiyle birebir aynıysa (ör. sadece sayfadaki sayaç/tarih değişmişse)
        parçalara ve anlam vektörlerine dokunulmaz, sadece sayfa bilgisi güncellenir.
        Dönüş: eklenen parça sayısı (metin aynıysa 0)."""
        yeni_parcalar = [p for p in chunk(metin) if len(p.strip()) >= 40]
        row = self.db.execute("SELECT id FROM sayfa WHERE url=?", (url,)).fetchone()
        if row:
            eski_parcalar = [r[0] for r in self.db.execute(
                "SELECT metin FROM parca WHERE sayfa_id=? ORDER BY id", (row[0],))]
            if eski_parcalar == yeni_parcalar:
                self.db.execute(
                    "UPDATE sayfa SET baslik=?, etag=?, son_degisiklik=?, ozet=?, "
                    "son_kontrol=datetime('now','localtime') WHERE id=?",
                    (baslik, etag, son_degisiklik, ozet, row[0]))
                return 0
        self.sil(url)
        cur = self.db.execute(
            "INSERT INTO sayfa(url, baslik, tur, etag, son_degisiklik, ozet, son_kontrol) "
            "VALUES (?,?,?,?,?,?,datetime('now','localtime'))",
            (url, baslik, tur, etag, son_degisiklik, ozet),
        )
        sid = cur.lastrowid
        bnorm = normalize(baslik or "")
        n = 0
        for p in yeni_parcalar:
            pid = self.db.execute(
                "INSERT INTO parca(sayfa_id, metin, ozet) VALUES (?,?,?)", (sid, p, metin_ozeti(p))
            ).lastrowid
            self.db.execute(
                "INSERT INTO parca_fts(rowid, norm, baslik_norm) VALUES (?,?,?)",
                (pid, arama_metni(p), bnorm),
            )
            n += 1
        return n

    def sil(self, url: str):
        row = self.db.execute("SELECT id FROM sayfa WHERE url=?", (url,)).fetchone()
        if not row:
            return
        for (pid,) in self.db.execute(
            "SELECT id FROM parca WHERE sayfa_id=?", (row[0],)
        ).fetchall():
            # contentless FTS5: silmek için 'delete' komutu ve orijinal değerler gerekir
            m = self.db.execute("SELECT metin FROM parca WHERE id=?", (pid,)).fetchone()[0]
            b = self.db.execute("SELECT baslik FROM sayfa WHERE id=?", (row[0],)).fetchone()[0]
            self.db.execute(
                "INSERT INTO parca_fts(parca_fts, rowid, norm, baslik_norm) VALUES('delete',?,?,?)",
                (pid, arama_metni(m), normalize(b or "")),
            )
        try:  # silinen parçaların anlam vektörleri de gitsin
            self.db.execute("DELETE FROM vektor WHERE parca_id IN (SELECT id FROM parca WHERE sayfa_id=?)",
                            (row[0],))
        except sqlite3.OperationalError:
            pass  # vektör tablosu henüz yok
        self.db.execute("DELETE FROM sayfa WHERE id=?", (row[0],))

    def bilgi(self, url: str) -> dict | None:
        r = self.db.execute("SELECT etag, son_degisiklik, ozet FROM sayfa WHERE url=?", (url,)).fetchone()
        return {"etag": r[0], "son_degisiklik": r[1], "ozet": r[2]} if r else None

    def kontrol_edildi(self, url: str):
        self.db.execute("UPDATE sayfa SET son_kontrol=datetime('now','localtime') WHERE url=?", (url,))

    def tum_urller(self) -> list[str]:
        return [r[0] for r in self.db.execute(
            "SELECT url FROM sayfa WHERE tur IN ('html','pdf') ORDER BY son_kontrol")]

    def ara(self, soru: str, limit: int = 4, max_karakter: int = 700) -> list[dict]:
        q = fts_query(soru)
        if not q:
            return []
        rows = self.db.execute(
            """
            SELECT s.url, s.baslik, s.tur, p.metin,
                   bm25(parca_fts, 1.0, 2.0) AS skor
            FROM parca_fts
            JOIN parca p ON p.id = parca_fts.rowid
            JOIN sayfa s ON s.id = p.sayfa_id
            WHERE parca_fts MATCH ? AND p.sablon = 0
            ORDER BY skor
            LIMIT ?
            """,
            (q, limit * 3),
        ).fetchall()
        sonuc, gorulen = [], set()
        for url, baslik, tur, metin, skor in rows:
            anahtar = (url, metin[:80])
            if anahtar in gorulen:
                continue
            gorulen.add(anahtar)
            sonuc.append({
                "baslik": baslik or "",
                "url": url,
                "tur": tur,
                "metin": metin[:max_karakter],
            })
            if len(sonuc) >= limit:
                break
        return sonuc

    def yeniden_dizinle(self):
        """Kayıtlı parçalardan arama tablosunu baştan kurar (tarama yapmadan)."""
        self.db.execute("DROP TABLE IF EXISTS parca_fts")
        self.db.executescript(SCHEMA)
        for pid, metin, baslik in self.db.execute(
            "SELECT p.id, p.metin, s.baslik FROM parca p JOIN sayfa s ON s.id=p.sayfa_id"
        ).fetchall():
            self.db.execute(
                "INSERT INTO parca_fts(rowid, norm, baslik_norm) VALUES (?,?,?)",
                (pid, arama_metni(metin), normalize(baslik or "")),
            )
        self.db.commit()

    def istatistik(self) -> dict:
        s = self.db.execute("SELECT COUNT(*) FROM sayfa").fetchone()[0]
        p, sab = self.db.execute("SELECT COUNT(*), COALESCE(SUM(sablon), 0) FROM parca").fetchone()
        return {"sayfa": s, "parca": p, "sablon": sab}
