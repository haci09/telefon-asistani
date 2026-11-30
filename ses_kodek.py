"""Telefon sesi dönüşümleri (sadece numpy): G.711 A-law / μ-law ve örnekleme hızı değişimi.

Telefon hattı 8 kHz, Gemini girişi 16 kHz, Gemini çıkışı 24 kHz'dir.
"""
import numpy as np


# ---------------------------------------------------------------- G.711
def _alaw_cozum_tablosu() -> np.ndarray:
    t = np.zeros(256, dtype=np.int16)
    for i in range(256):
        a = i ^ 0x55
        isaret = a & 0x80
        us = (a >> 4) & 0x07
        mant = a & 0x0F
        if us == 0:
            deger = (mant << 4) + 8
        else:
            deger = ((mant << 4) + 0x108) << (us - 1)
        t[i] = deger if isaret else -deger
    return t


def _ulaw_cozum_tablosu() -> np.ndarray:
    t = np.zeros(256, dtype=np.int16)
    for i in range(256):
        u = ~i & 0xFF
        isaret = u & 0x80
        us = (u >> 4) & 0x07
        mant = u & 0x0F
        deger = (((mant << 3) + 0x84) << us) - 0x84
        t[i] = -deger if isaret else deger
    return t


_ALAW_COZ = _alaw_cozum_tablosu()
_ULAW_COZ = _ulaw_cozum_tablosu()


def _kodla_tablosu(coz: np.ndarray) -> np.ndarray:
    """65536 girdili kodlama tablosu: her 16-bit örnek için en yakın G.711 kodu."""
    sirali = np.argsort(coz.astype(np.int32))
    degerler = coz[sirali].astype(np.int32)
    tum = np.arange(-32768, 32768, dtype=np.int32)
    idx = np.searchsorted(degerler, tum)
    idx = np.clip(idx, 1, len(degerler) - 1)
    sol, sag = degerler[idx - 1], degerler[idx]
    en_yakin = np.where(np.abs(tum - sol) <= np.abs(sag - tum), idx - 1, idx)
    return sirali[en_yakin].astype(np.uint8)


_ALAW_KODLA = _kodla_tablosu(_ALAW_COZ)
_ULAW_KODLA = _kodla_tablosu(_ULAW_COZ)


def coz(veri: bytes, pt: int) -> np.ndarray:
    """RTP yükünü (PT 8 = A-law, 0 = μ-law) 16-bit örneklere çevirir."""
    b = np.frombuffer(veri, dtype=np.uint8)
    return (_ALAW_COZ if pt == 8 else _ULAW_COZ)[b]


def kodla(ornekler: np.ndarray, pt: int) -> bytes:
    idx = ornekler.astype(np.int32) + 32768
    return (_ALAW_KODLA if pt == 8 else _ULAW_KODLA)[idx].tobytes()


# ---------------------------------------------------------------- örnekleme
def yukselt_8k_16k(x: np.ndarray, onceki: int = 0) -> tuple[np.ndarray, int]:
    """8 kHz -> 16 kHz (doğrusal ara değer). Parçalar arası süreklilik için son örnek döner."""
    if len(x) == 0:
        return x.astype(np.int16), onceki
    x32 = x.astype(np.float32)
    ara = (np.concatenate(([onceki], x32[:-1])) + x32) / 2.0
    y = np.empty(len(x) * 2, dtype=np.float32)
    y[0::2], y[1::2] = ara, x32
    return np.clip(y, -32768, 32767).astype(np.int16), int(x[-1])


class Dusurucu24k8k:
    """24 kHz -> 8 kHz: 3.4 kHz alçak geçiren FIR + 3'te bir örnek (parçalar arası durumlu)."""

    def __init__(self, uzunluk: int = 63):
        n = np.arange(uzunluk) - (uzunluk - 1) / 2
        kesim = 3400 / 24000
        h = 2 * kesim * np.sinc(2 * kesim * n) * np.hamming(uzunluk)
        self.h = (h / h.sum()).astype(np.float32)
        self.gecmis = np.zeros(uzunluk - 1, dtype=np.float32)
        self.faz = 0

    def isle(self, x: np.ndarray) -> np.ndarray:
        if len(x) == 0:
            return np.zeros(0, dtype=np.int16)
        tam = np.concatenate((self.gecmis, x.astype(np.float32)))
        suzulmus = np.convolve(tam, self.h, mode="valid")      # len == len(x)
        self.gecmis = tam[-(len(self.h) - 1):]
        cikti = suzulmus[self.faz::3]
        self.faz = (self.faz - len(x)) % 3
        return np.clip(cikti, -32768, 32767).astype(np.int16)

    def sifirla(self):
        self.gecmis[:] = 0
        self.faz = 0
