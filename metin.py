"""Türkçe metin normalizasyonu ve arama sorgusu hazırlama."""
import re

_TR_MAP = str.maketrans({
    "I": "ı", "İ": "i",
})
_ASCII_MAP = str.maketrans({
    "ı": "i", "ğ": "g", "ü": "u", "ş": "s", "ö": "o", "ç": "c",
    "â": "a", "î": "i", "û": "u",
})

# Aramada anlam taşımayan sık kelimeler (normalize edilmiş hâlleriyle)
STOPWORDS = {
    "ve", "veya", "ile", "bir", "bu", "su", "o", "da", "de", "mi", "mu",
    "ne", "nedir", "zaman", "ne zaman", "nasil", "hangi", "icin", "gibi",
    "merhaba", "acaba", "lutfen", "sey", "ben", "biz", "siz", "var", "mi",
    "midir", "kadar", "en", "cok", "daha", "olan", "olarak", "ki",
    "hocam", "bey", "hanim", "soyler", "misiniz", "musunuz", "ogrenmek",
    "istiyorum", "bilgi", "alabilir", "miyim",
}


def normalize(text: str) -> str:
    """Küçük harfe çevirir (Türkçe kurallarıyla), Türkçe karakterleri ASCII'ye indirger."""
    text = text.translate(_TR_MAP).lower().translate(_ASCII_MAP)
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def tokens(text: str) -> list[str]:
    return [t for t in normalize(text).split() if len(t) > 1 and t not in STOPWORDS]


def fts_query(text: str) -> str:
    """Doğal dil sorusunu FTS5 sorgusuna çevirir.

    Türkçe ekler için kaba bir kök yaklaşımı: 5 harften uzun kelimelerin
    ilk 5 harfi ile önek araması yapılır ("haftasinin" -> "hafta*",
    "kaydi" ile "kayit" ayrı tutulur ama "kayit*" "kayitlari"nı yakalar).
    """
    parts = []
    for t in tokens(text):
        if not t.isalnum():
            continue
        if len(t) > 5:
            parts.append(f"{t[:5]}*")
        else:
            parts.append(f"{t}*")
    # Tekrarları at, sırayı koru
    seen, uniq = set(), []
    for p in parts:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return " OR ".join(uniq)


def chunk(text: str, size: int = 900, overlap: int = 150) -> list[str]:
    """Metni paragraf sınırlarına dikkat ederek parçalara böler."""
    text = re.sub(r"[ \t]+", " ", text)
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    chunks, cur = [], ""
    for p in paras:
        if len(cur) + len(p) + 1 <= size:
            cur = f"{cur}\n{p}" if cur else p
            continue
        if cur:
            chunks.append(cur)
            cur = cur[-overlap:] + "\n" + p if overlap else p
        else:
            cur = p
        while len(cur) > size:
            chunks.append(cur[:size])
            cur = cur[size - overlap:]
    if cur.strip():
        chunks.append(cur)
    return chunks


_DONEM_AYLARI = {
    "guz": ("eylul", "ekim", "kasim", "aralik", "ocak"),
    "bahar": ("subat", "mart", "nisan", "mayis"),
    "yaz": ("haziran", "temmuz", "agustos"),
}


def donem_ipuclari(norm_metin: str) -> str:
    """Normalize metindeki ay adlarından dönem kelimeleri üretir (sadece arama için).

    Akademik takvim satırlarında "bahar" kelimesi çoğu zaman geçmez; "10-12 Subat 2027"
    satırının "bahar ders kayit" aramasında bulunabilmesi için eklenir.
    """
    kelimeler = set(norm_metin.split())
    return " ".join(d for d, aylar in _DONEM_AYLARI.items()
                    if any(a in kelimeler for a in aylar))
